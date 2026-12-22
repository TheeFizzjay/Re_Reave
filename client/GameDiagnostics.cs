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
        private const int Tail = 65536, ReadSize = 32768, PendingLimit = 65536, BatchLimit = 450, LineLimit = 450;
        private static readonly Regex WindowsUser = new Regex(@"(?i)([A-Z]:\\Users\\)[^\\/:]+", RegexOptions.CultureInvariant);
        private static readonly Regex UnixUser = new Regex(@"(?i)(/home/)[^/\s:]+", RegexOptions.CultureInvariant);
        private static readonly Regex Bearer = new Regex(@"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", RegexOptions.CultureInvariant);
        private static readonly Regex Secret = new Regex(@"(?i)\b([A-Za-z0-9_]*(?:token|password|passwd|secret|proof|authorization|cookie|api[_-]?key|session|link[_-]?code))\b([""']?\s*[:=]\s*[""']?)([^\s,;""']+)", RegexOptions.CultureInvariant);
        private static readonly Regex Url = new Regex(@"(?i)\bhttps?://[^\s<>""']+", RegexOptions.CultureInvariant);
        private static readonly Regex IPv4 = new Regex(@"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", RegexOptions.CultureInvariant);
        private static readonly Regex IPv6 = new Regex(@"(?<![\w:])(?:(?:[0-9a-f]{0,4}:){3,}[0-9a-f]{0,4}|[0-9a-f]{0,4}::(?:[0-9a-f]{0,4}:)*[0-9a-f]{0,4})(?![\w:])", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        private static readonly Regex Trace = new Regex(@"(?i)\btrace[_ -]?id\s*[:=]?\s*([A-Za-z0-9_.-]{8,120})|(?<![A-Za-z0-9_])(-?\d{8,}_\d{10,}_\d+)(?![A-Za-z0-9_])", RegexOptions.CultureInvariant);
        private static readonly Regex Error = new Regex(@"(?i)\b(error|exception|failed|fatal|occurr?ed)\b|\b[A-Za-z_][A-Za-z0-9_.]*Exception\b|\bXR_ERROR_[A-Z0-9_]+\b", RegexOptions.CultureInvariant);
        private static readonly Regex Warning = new Regex(@"(?i)\bwarn(?:ing)?\b", RegexOptions.CultureInvariant);
        private static readonly Regex ExplicitError = new Regex(@"(?i)\[(?:ERROR|FATAL)\]|\{!ERROR!\}|\b(?:fatal|error):", RegexOptions.CultureInvariant);
        private static readonly Regex ExplicitWarning = new Regex(@"(?i)\[(?:WARN(?:ING)?)\]|\{WARNING\}|\bwarning:", RegexOptions.CultureInvariant);
        private static readonly Regex GenericScreen = new Regex(@"(?i)\ban error has occurr?ed\b", RegexOptions.CultureInvariant);
        private static readonly Regex Telemetry = new Regex(@"(?i)\b(?:www\.)?facebook\.com\b|\b(?:config\.uca|cdp)\.cloud\.unity3d\.com\b|trimSchemaRequest|AnalyticsLifeTime", RegexOptions.CultureInvariant);
        private static readonly Regex TelemetryFailure = new Regex(@"(?i)curl|could not connect|couldn't connect|\b(?:failed|failure|error|errored|transienterror)\b|\b(?:timed?\s*out|timeout)\b", RegexOptions.CultureInvariant);
        private static readonly Regex LoaderWarning = new Regex(@"(?i)\bRemoteAPI(?:\s+is)?\s+(?:unavailable|disabled)|\bRemoteAPI\b.*\b(?:continuing with cached|using cached|cached generation settings)", RegexOptions.CultureInvariant);
        private static readonly Regex HttpException = new Regex(@"(?i)\b(?:System\.Net\.Http\.)?HttpRequestException\b", RegexOptions.CultureInvariant);
        private static readonly Regex LoaderStack = new Regex(@"(?i)(?:^|\s)(?:at|--->)\s+(?:MelonLoader|System\.Net\.Http|RemoteAPI)\b", RegexOptions.CultureInvariant);
        private static readonly Regex Timestamp = new Regex(@"^\s*(?:\[\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?\]\s*|(?<code>E\d{4})\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?\s*|\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?\s+)", RegexOptions.CultureInvariant);
        private static readonly Regex Noise = new Regex(@"(?i)(?:\bName=XR_[A-Z0-9_]+\b|\bXR_[A-Z0-9_]+\s*:\s*Version=|\bXR_[A-Z0-9_]+\s+(?:extension\s+)?(?:available|supported|enabled)\b|\bXR_(?:EXT|KHR|FB|META|OCULUS|MSFT|VARJO|HTC|VALVE|ULTRALEAP|ALMALENCE|MNDX|QCOM|PICO|BYTEDANCE|EPIC|MONADO|VIVE)_[A-Z0-9_]+\b|XRTextureManager::|RenderTexture::Create|IVRDeviceCallback_[A-Za-z0-9_]*Texture)", RegexOptions.CultureInvariant);
        private static readonly Regex Outbound = new Regex(@"(?i)https?://|www\.facebook\.com|(?:config\.uca|cdp)\.cloud\.unity3d\.com|\b(?:analytics|telemetry|remoteapi)\b|crash\s*report|sent to (?:the )?developer|sending|outbound", RegexOptions.CultureInvariant);
        private static readonly Regex Boundary = new Regex(@"\n|(?=\[OVRPlugin\]\[(?:INFO|ERROR|WARN(?:ING)?|DEBUG|TRACE|VERBOSE)\])|(?=E\d{4}\s+\d{2}:\d{2}:\d{2})|(?=\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3}\s+\{)", RegexOptions.CultureInvariant);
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
                    ProcessChunk(item.Value, new byte[0], Path.GetFileName(item.Key), true);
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
                            long tail = state.Position; stream.Position = tail; int value;
                            do { value = stream.ReadByte(); if (value >= 0) state.Position++; } while (value >= 0 && value != 10);
                            if (value < 0 || state.Position == length) state.Position = tail;
                        }
                    }
                    else state.Position = length;
                }
                else if (length < state.Position || (state.Prefix != null && !Same(prefix, state.Prefix)))
                { state.Position = 0; state.Pending = new byte[0]; state.LoaderWarning = DateTime.MinValue; }
                state.Prefix = prefix;
                if (length <= state.Position) return;
                stream.Position = state.Position;
                int size = (int)Math.Min(ReadSize, length - state.Position);
                byte[] data = new byte[size]; int read = stream.Read(data, 0, size); if (read <= 0) return;
                state.Position += read;
                if (read != size) Array.Resize(ref data, read);
                ProcessChunk(state, data, Path.GetFileName(path));
            }
        }

        private void ProcessChunk(State state, byte[] data, string source, bool finish = false)
        {
            byte[] combined = new byte[state.Pending.Length + data.Length];
            Array.Copy(state.Pending, 0, combined, 0, state.Pending.Length); Array.Copy(data, 0, combined, state.Pending.Length, data.Length);
            int incomplete = finish ? 0 : IncompleteUtf8(combined);
            string text = Decode(combined, 0, combined.Length - incomplete); int start = 0;
            foreach (Match boundary in Boundary.Matches(text))
            {
                int index = boundary.Index;
                if (index > start) AddSegment(text.Substring(start, index - start), source, state);
                start = index + boundary.Length;
            }
            if (finish)
            {
                if (start < text.Length) AddSegment(text.Substring(start), source, state);
                state.Pending = new byte[0]; return;
            }
            string remaining = start < text.Length ? text.Substring(start) : "";
            if (remaining.Length > PendingLimit)
            {
                int keep = remaining.Length - PendingLimit;
                AddSegment(remaining.Substring(0, keep), source, state);
                remaining = remaining.Substring(keep);
            }
            byte[] pending = Encoding.UTF8.GetBytes(remaining);
            state.Pending = new byte[pending.Length + incomplete];
            Array.Copy(pending, 0, state.Pending, 0, pending.Length);
            if (incomplete > 0) Array.Copy(combined, combined.Length - incomplete, state.Pending, pending.Length, incomplete);
        }

        private void AddSegment(string text, string source, State state)
        {
            if (text.Length <= LineLimit) { Add(text, source, state); return; }
            var matches = new List<Match>(); var priority = new HashSet<int>();
            foreach (Match match in Trace.Matches(text)) { matches.Add(match); priority.Add(match.Index); }
            foreach (Match match in GenericScreen.Matches(text)) { matches.Add(match); priority.Add(match.Index); }
            foreach (Match match in Error.Matches(text)) matches.Add(match);
            matches.Sort((left, right) => left.Index.CompareTo(right.Index));
            int prefix = LineLimit;
            foreach (Match match in matches)
                if (match.Index < prefix && match.Index + match.Length > prefix) prefix = match.Index;
            if (prefix > 0) Add(text.Substring(0, prefix), source, state);
            int last = prefix, count = 0, important = 0;
            foreach (Match match in matches)
            {
                if (match.Index + match.Length <= last) continue;
                bool high = priority.Contains(match.Index);
                if (high ? important >= 16 : count >= 8) continue;
                int start = Math.Max(0, match.Index - 120), length = Math.Min(LineLimit, text.Length - start);
                Add(text.Substring(start, length), source, state); last = start + length;
                if (high) important++; else count++;
            }
        }

        private static int IncompleteUtf8(byte[] data)
        {
            int start = data.Length - 1;
            while (start >= 0 && data.Length - start <= 4 && (data[start] & 0xC0) == 0x80) start--;
            if (start < 0) return 0;
            int lead = data[start], expected = (lead & 0xE0) == 0xC0 ? 2 : (lead & 0xF0) == 0xE0 ? 3 : (lead & 0xF8) == 0xF0 ? 4 : 0;
            return expected > data.Length - start ? data.Length - start : 0;
        }

        private static bool Same(byte[] a, byte[] b)
        {
            int length = Math.Min(a.Length, b.Length); for (int index = 0; index < length; index++) if (a[index] != b[index]) return false; return true;
        }

        private static string Decode(byte[] data, int start = 0, int count = -1)
        { if (count < 0) count = data.Length - start; return Encoding.UTF8.GetString(data, start, count).Trim('\uFEFF', '\r'); }

        private void Add(string line, string source, State state)
        {
            if (string.IsNullOrWhiteSpace(line) || line.IndexOf("[Reave Community]", StringComparison.OrdinalIgnoreCase) >= 0) return;
            string safe = Sanitize(line, LineLimit); if (safe.Length == 0) return;
            DateTime now = DateTime.UtcNow;
            if (LoaderWarning.IsMatch(safe)) state.LoaderWarning = now;
            bool loaderContext = state.LoaderWarning != DateTime.MinValue && (now - state.LoaderWarning).TotalSeconds < 10;
            if (loaderContext && LoaderStack.IsMatch(safe)) return;
            string level = Classify(safe);
            if (loaderContext && HttpException.IsMatch(safe) && !GenericScreen.IsMatch(safe)) level = "warning";
            if (level == "info" && Noise.IsMatch(safe)) return;
            string key = DedupeKey(safe, loaderContext); int cooldown = key.StartsWith("telemetry:", StringComparison.Ordinal) || key.StartsWith("loader:", StringComparison.Ordinal) ? 300 : 30;
            if (seen.TryGetValue(key, out DateTime previous) && (now - previous).TotalSeconds < cooldown) return;
            seen[key] = now;
            if (seen.Count > 300)
            {
                var old = new List<string>(); foreach (KeyValuePair<string, DateTime> item in seen) if ((now - item.Value).TotalSeconds > 300) old.Add(item.Key);
                foreach (string keyToRemove in old) seen.Remove(keyToRemove);
                if (seen.Count > 300) seen.Clear();
            }
            string id = TraceId(safe);
            string content = "[" + source + "] " + safe;
            if (content.Length > 490) content = content.Substring(0, 490);
            if (level == "error" || GenericScreen.IsMatch(safe) || (id.Length > 0 && level != "warning"))
            {
                Flush(); Emit(GameEvent("game_log", "error", content, id));
            }
            else if (level == "warning")
            {
                Flush(); Emit(GameEvent("game_log", "warning", content, id));
            }
            else
            {
                if (batchSize + content.Length + 1 > BatchLimit) Flush();
                batch.Add(content); batchSize += content.Length + 1;
                if (batch.Count >= 4 || batchSize >= BatchLimit) Flush();
            }
            if (Outbound.IsMatch(safe)) Emit(GameEvent("outbound", "info", "Game log notice (not proof of delivery): " + content));
        }

        public static string Classify(string text)
        {
            if (string.IsNullOrEmpty(text)) return "info";
            if (GenericScreen.IsMatch(text)) return "error";
            if (Telemetry.IsMatch(text) && TelemetryFailure.IsMatch(text)) return "warning";
            if (LoaderWarning.IsMatch(text) || (text.IndexOf("RemoteAPI", StringComparison.OrdinalIgnoreCase) >= 0 && HttpException.IsMatch(text))) return "warning";
            if (ExplicitWarning.IsMatch(text)) return "warning";
            if (ExplicitError.IsMatch(text)) return "error";
            if (Warning.IsMatch(text)) return "warning";
            return Error.IsMatch(text) ? "error" : "info";
        }

        private static string TraceId(string text)
        {
            Match trace = Trace.Match(text ?? ""); if (!trace.Success) return "";
            string id = (trace.Groups[1].Success ? trace.Groups[1].Value : trace.Groups[2].Value).TrimEnd('.');
            if (id.Length > 120) id = id.Substring(0, 120);
            if (trace.Groups[1].Success && !Regex.IsMatch(id, @"[0-9_-]")) return "";
            return id;
        }

        private static string DedupeKey(string text, bool loaderContext)
        {
            if (Telemetry.IsMatch(text) && TelemetryFailure.IsMatch(text))
            {
                if (text.IndexOf("facebook.com", StringComparison.OrdinalIgnoreCase) >= 0) return "telemetry:facebook";
                if (text.IndexOf("config.uca.cloud.unity3d.com", StringComparison.OrdinalIgnoreCase) >= 0) return "telemetry:unity-config";
                if (text.IndexOf("cdp.cloud.unity3d.com", StringComparison.OrdinalIgnoreCase) >= 0) return "telemetry:unity-cdp";
                return "telemetry:other";
            }
            if (LoaderWarning.IsMatch(text)) return "loader:remoteapi:status";
            if (HttpException.IsMatch(text) && (loaderContext || text.IndexOf("RemoteAPI", StringComparison.OrdinalIgnoreCase) >= 0)) return "loader:remoteapi:exception";
            return Timestamp.Replace(text, match => match.Groups["code"].Success ? match.Groups["code"].Value + " " : "").Trim();
        }

        private void Flush()
        {
            if (batch.Count > 0) Emit(GameEvent("game_log", "info", string.Join("\n", batch.ToArray())));
            batch.Clear(); batchSize = 0; lastFlush = DateTime.UtcNow;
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
        { public long Position; public byte[] Prefix; public byte[] Pending = new byte[0]; public DateTime LoaderWarning = DateTime.MinValue; }
    }
}
