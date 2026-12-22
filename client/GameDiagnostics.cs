using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace ReaveCommunity.Client
{
    // The normal VR executable uses this file reader; no Python, firewall, or administrator is required.
    public sealed class GameDiagnostics
    {
        private const int Tail = 16384, ReadSize = 32768, BatchLimit = 450, LineLimit = 450;
        private static readonly Regex WindowsUser = new Regex(@"(?i)([A-Z]:\\Users\\)[^\\/:]+", RegexOptions.CultureInvariant);
        private static readonly Regex UnixUser = new Regex(@"(?i)(/home/)[^/\s:]+", RegexOptions.CultureInvariant);
        private static readonly Regex Bearer = new Regex(@"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", RegexOptions.CultureInvariant);
        private static readonly Regex Secret = new Regex(@"(?i)\b([A-Za-z0-9_]*(?:token|password|passwd|secret|proof|authorization|cookie|api[_-]?key))\b([""']?\s*[:=]\s*[""']?)([^\s,;""']+)", RegexOptions.CultureInvariant);
        private static readonly Regex Url = new Regex(@"(?i)\bhttps?://[^\s<>""']+", RegexOptions.CultureInvariant);
        private static readonly Regex IPv4 = new Regex(@"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", RegexOptions.CultureInvariant);
        private static readonly Regex IPv6 = new Regex(@"(?<![\w:])(?:(?:[0-9a-f]{0,4}:){3,}[0-9a-f]{0,4}|[0-9a-f]{0,4}::(?:[0-9a-f]{0,4}:)*[0-9a-f]{0,4})(?![\w:])", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        private static readonly Regex Trace = new Regex(@"(?i)\btrace[_ ]?id\s*[:=]?\s*([A-Za-z0-9_.-]+)|(-?\d{8,}_\d{10,}_\d+)", RegexOptions.CultureInvariant);
        private static readonly Regex Error = new Regex(@"(?i)\b(error|exception|failed|fatal|trace[_ ]?id|occurr?ed)\b", RegexOptions.CultureInvariant);
        private static readonly Regex Warning = new Regex(@"(?i)\bwarn(?:ing)?\b", RegexOptions.CultureInvariant);
        private static readonly Regex Outbound = new Regex(@"(?i)https?://|www\.facebook\.com|analytics|telemetry|crash\s*report|remoteapi|sent to (?:the )?developer|sending|outbound", RegexOptions.CultureInvariant);
        private readonly object gate = new object();
        private readonly Dictionary<string, State> states = new Dictionary<string, State>(StringComparer.OrdinalIgnoreCase);
        private readonly Dictionary<string, DateTime> seen = new Dictionary<string, DateTime>(StringComparer.Ordinal);
        private readonly List<string> batch = new List<string>();
        private readonly Action<Dictionary<string, object>> emit;
        private readonly ManualResetEvent stop = new ManualResetEvent(false);
        private readonly string[] paths;
        private readonly DateTime processStart;
        private Thread worker;
        private int batchSize;
        private string batchLevel = "info", batchTrace = "";
        private DateTime lastFlush = DateTime.MinValue;
        private bool closed;

        public GameDiagnostics(string gameDirectory, Action<Dictionary<string, object>> emit) : this(LogPaths(gameDirectory), emit, ProcessStart()) { }
        public GameDiagnostics(string[] paths, Action<Dictionary<string, object>> emit, DateTime processStart)
        {
            this.paths = paths ?? new string[0]; this.emit = emit ?? delegate { }; this.processStart = processStart;
        }

        public void Start()
        {
            lock (gate)
            {
                if (worker != null || closed) return;
                Poll();
                worker = new Thread(Run) { IsBackground = true, Name = "ReaveCommunity.GameDiagnostics" };
                worker.Start();
            }
        }

        public void Stop()
        {
            lock (gate) { if (closed) return; closed = true; }
            stop.Set();
            if (worker != null && worker.IsAlive) worker.Join(1000);
            lock (gate)
            {
                Poll();
                foreach (KeyValuePair<string, State> item in states)
                {
                    if (item.Value.Pending.Length == 0) continue;
                    Add(Decode(item.Value.Pending), Path.GetFileName(item.Key)); item.Value.Pending = new byte[0];
                }
                Flush();
            }
        }

        public void Poll()
        {
            lock (gate)
            {
                foreach (string path in paths) try { Scan(path); } catch (IOException) { } catch (UnauthorizedAccessException) { }
                if ((DateTime.UtcNow - lastFlush).TotalSeconds >= 1.5) Flush();
            }
        }

        private void Run()
        {
            while (!stop.WaitOne(500)) try { Poll(); } catch (Exception) { }
        }

        private void Scan(string path)
        {
            if (string.IsNullOrEmpty(path)) return;
            var info = new FileInfo(path); if (!info.Exists) return;
            State state; states.TryGetValue(path, out state);
            using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            {
                long length = stream.Length; byte[] prefix = new byte[(int)Math.Min(128, length)];
                if (prefix.Length > 0) stream.Read(prefix, 0, prefix.Length);
                if (state == null)
                {
                    state = new State(); states[path] = state;
                    if (info.LastWriteTimeUtc >= processStart.AddSeconds(-10))
                    {
                        state.Position = Math.Max(0, length - Tail);
                        if (state.Position > 0)
                        {
                            stream.Position = state.Position; int value; do { value = stream.ReadByte(); state.Position++; } while (value >= 0 && value != 10);
                        }
                    }
                    else state.Position = length;
                }
                else if (length < state.Position || (state.Prefix != null && !Same(prefix, state.Prefix)))
                { state.Position = 0; state.Pending = new byte[0]; }
                state.Prefix = prefix;
                if (length <= state.Position) return;
                stream.Position = state.Position;
                int size = (int)Math.Min(ReadSize, length - state.Position);
                byte[] data = new byte[size]; int read = stream.Read(data, 0, size); if (read <= 0) return;
                state.Position += read;
                byte[] combined = new byte[state.Pending.Length + read]; Array.Copy(state.Pending, 0, combined, 0, state.Pending.Length); Array.Copy(data, 0, combined, state.Pending.Length, read);
                int start = 0;
                for (int index = 0; index < combined.Length; index++) if (combined[index] == 10)
                {
                    Add(Decode(combined, start, index - start), Path.GetFileName(path)); start = index + 1;
                }
                int pending = Math.Min(4096, combined.Length - start); state.Pending = new byte[pending];
                if (pending > 0) Array.Copy(combined, combined.Length - pending, state.Pending, 0, pending);
            }
        }

        private static bool Same(byte[] a, byte[] b)
        {
            int length = Math.Min(a.Length, b.Length); for (int index = 0; index < length; index++) if (a[index] != b[index]) return false; return true;
        }

        private static string Decode(byte[] data, int start = 0, int count = -1)
        { if (count < 0) count = data.Length - start; return Encoding.UTF8.GetString(data, start, count).Trim('\uFEFF', '\r', '\n'); }

        private void Add(string line, string source)
        {
            if (string.IsNullOrWhiteSpace(line) || line.IndexOf("[Reave Community]", StringComparison.OrdinalIgnoreCase) >= 0) return;
            string safe = Sanitize(line, LineLimit); if (safe.Length == 0) return;
            DateTime now = DateTime.UtcNow;
            if (seen.TryGetValue(safe, out DateTime previous) && (now - previous).TotalSeconds < 30) return;
            seen[safe] = now;
            if (seen.Count > 300)
            {
                var old = new List<string>(); foreach (KeyValuePair<string, DateTime> item in seen) if ((now - item.Value).TotalSeconds > 60) old.Add(item.Key);
                foreach (string key in old) seen.Remove(key);
                if (seen.Count > 300) seen.Clear();
            }
            string level = Error.IsMatch(safe) ? "error" : Warning.IsMatch(safe) ? "warning" : "info";
            Match trace = Trace.Match(safe); string id = trace.Success ? (trace.Groups[1].Success ? trace.Groups[1].Value : trace.Groups[2].Value) : "";
            if (id.Length > 120) id = id.Substring(0, 120);
            string content = "[" + source + "] " + safe;
            if (content.Length > 490) content = content.Substring(0, 490);
            if (id.Length > 0 || safe.IndexOf("AN ERROR HAS", StringComparison.OrdinalIgnoreCase) >= 0 || safe.IndexOf("Exception", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                Flush(); Emit(GameEvent("game_log", "error", content, id));
            }
            else
            {
                if (batchSize + content.Length + 1 > BatchLimit) Flush();
                batch.Add(content); batchSize += content.Length + 1;
                if (level == "error" || (level == "warning" && batchLevel == "info")) batchLevel = level;
                if (batch.Count >= 4 || batchSize >= BatchLimit) Flush();
            }
            if (Outbound.IsMatch(safe)) Emit(GameEvent("outbound", "info", "Game log notice (not proof of delivery): " + content));
        }

        private void Flush()
        {
            if (batch.Count > 0) Emit(GameEvent("game_log", batchLevel, string.Join("\n", batch.ToArray()), batchTrace));
            batch.Clear(); batchSize = 0; batchLevel = "info"; batchTrace = ""; lastFlush = DateTime.UtcNow;
        }

        private void Emit(Dictionary<string, object> value) { try { emit(value); } catch (Exception) { } }

        public static Dictionary<string, object> GameEvent(string type, string level, string message, string trace = "")
        {
            var value = new Dictionary<string, object>(StringComparer.Ordinal) { { "type", type }, { "source", "game" }, { "level", level }, { "message", Sanitize(message, 490) } };
            if (!string.IsNullOrEmpty(trace)) value["trace_id"] = trace;
            return value;
        }

        public static string Sanitize(string text, int maximum = 490)
        {
            if (text == null) return "";
            text = text.Replace("\0", ""); text = WindowsUser.Replace(text, "$1<user>"); text = UnixUser.Replace(text, "$1<user>");
            text = Bearer.Replace(text, "Bearer [REDACTED]"); text = Secret.Replace(text, "$1$2[REDACTED]");
            text = Url.Replace(text, match => { string value = match.Value; int split = value.IndexOf("://", StringComparison.Ordinal); string authority = value.Substring(split + 3); int end = authority.IndexOfAny(new[] { '/', '?', '#' }); if (end >= 0) authority = authority.Substring(0, end); int at = authority.LastIndexOf('@'); if (at >= 0) authority = authority.Substring(at + 1); return value.Substring(0, split + 3) + authority + "/[path-redacted]"; });
            text = IPv4.Replace(text, match => match.Value == "127.0.0.1" || match.Value == "0.0.0.0" ? match.Value : "[IP]");
            text = IPv6.Replace(text, match => match.Value == "::1" || match.Value == "::" ? match.Value : "[IPv6]");
            text = Regex.Replace(text, "@(everyone|here)", "@ $1", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant).Replace("```", "` ` `");
            return text.Length > maximum ? text.Substring(0, maximum) : text;
        }

        public static string[] LogPaths(string gameDirectory)
        {
            if (string.IsNullOrEmpty(gameDirectory)) return new string[0];
            var paths = new List<string>();
            void AddPath(string path) { if (!string.IsNullOrEmpty(path) && !paths.Contains(path)) paths.Add(path); }
            AddPath(Path.Combine(gameDirectory, "MelonLoader", "Latest.log")); AddPath(Path.Combine(gameDirectory, "MelonLoader", "Logs", "Latest.log"));
            AddPath(Path.Combine(gameDirectory, "Player.log")); AddPath(Path.Combine(gameDirectory, "Reave_Data", "output_log.txt"));
            string company = "Alta", product = "Reave";
            try
            {
                foreach (string data in Directory.GetDirectories(gameDirectory, "*_Data"))
                {
                    AddPath(Path.Combine(data, "output_log.txt")); string file = Path.Combine(data, "app.info");
                    if (!File.Exists(file)) continue;
                    string[] lines = File.ReadAllLines(file); if (lines.Length >= 2 && !string.IsNullOrWhiteSpace(lines[0]) && !string.IsNullOrWhiteSpace(lines[1])) { company = lines[0].Trim(); product = lines[1].Trim(); break; }
                }
            }
            catch (IOException) { } catch (UnauthorizedAccessException) { }
            string profile = Environment.GetEnvironmentVariable("USERPROFILE");
            if (string.IsNullOrWhiteSpace(profile)) profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            if (!string.IsNullOrWhiteSpace(profile) && !company.Contains("/") && !company.Contains("\\") && !product.Contains("/") && !product.Contains("\\"))
                AddPath(Path.Combine(profile, "AppData", "LocalLow", company, product, "Player.log"));
            return paths.ToArray();
        }

        public static string GameDirectory()
        {
            string explicitPath = Environment.GetEnvironmentVariable("REAVE_GAME_DIR"); if (!string.IsNullOrWhiteSpace(explicitPath)) return explicitPath;
            try { string executable = Process.GetCurrentProcess().MainModule.FileName; if (!string.IsNullOrEmpty(executable) && executable.IndexOf("reave", StringComparison.OrdinalIgnoreCase) >= 0) return Path.GetDirectoryName(executable); } catch (Exception) { }
            string directory = AppDomain.CurrentDomain.BaseDirectory; if (string.IsNullOrWhiteSpace(directory)) directory = Directory.GetCurrentDirectory();
            directory = directory.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            if (string.Equals(Path.GetFileName(directory), "Managed", StringComparison.OrdinalIgnoreCase)) directory = Path.GetDirectoryName(directory);
            string name = Path.GetFileName(directory); if (!string.IsNullOrEmpty(name) && name.EndsWith("_Data", StringComparison.OrdinalIgnoreCase)) directory = Path.GetDirectoryName(directory);
            return directory;
        }

        private static DateTime ProcessStart()
        { try { return Process.GetCurrentProcess().StartTime.ToUniversalTime(); } catch (Exception) { return DateTime.UtcNow.AddMinutes(-2); } }

        private sealed class State
        { public long Position; public byte[] Prefix; public byte[] Pending = new byte[0]; }
    }
}
