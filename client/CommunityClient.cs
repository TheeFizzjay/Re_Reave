using System;
using System.Collections.Generic;
using System.IO;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace ReaveCommunity.Client
{
    public sealed class CommunityClient
    {
        private const int DiagnosticLimit = 64;
        private readonly Settings settings;
        private readonly Action<string> log;
        private readonly Action<string> warning;
        private readonly object gate = new object();
        private readonly object socketGate = new object();
        private readonly Dictionary<int, Peer> peers = new Dictionary<int, Peer>();
        private readonly Queue<Dictionary<string, object>> diagnostics = new Queue<Dictionary<string, object>>();
        private readonly Queue<Dictionary<string, object>> urgentDiagnostics = new Queue<Dictionary<string, object>>();
        private readonly Queue<Dictionary<string, object>> accountRequests = new Queue<Dictionary<string, object>>();
        private readonly Queue<Dictionary<string, object>> accountResponses = new Queue<Dictionary<string, object>>();
        private readonly Dictionary<string, string> accountPending = new Dictionary<string, string>(StringComparer.Ordinal);
        private readonly ManualResetEvent stopEvent = new ManualResetEvent(false);
        private readonly UTF8Encoding utf8 = new UTF8Encoding(false, true);
        private TcpClient socket;
        private Thread worker;
        private volatile bool running;
        private bool started, diagnosticsWarned;
        private string state = "disabled";
        private string lastError = "";
        private int identifier, accountRequestId;
        private bool accountsAvailable, accountsRequired, transportReady, accountAuthenticated;
        private string accountSession = "", accountName = "";
        private Pose latestPose;
        private bool hasPose;

        public CommunityClient(Settings settings, Action<string> log, Action<string> warning)
        { this.settings = settings; this.log = log ?? delegate { }; this.warning = warning ?? delegate { }; }

        public string State { get { lock (gate) return state; } }
        public string LastError { get { lock (gate) return lastError; } }
        public int Id { get { lock (gate) return identifier; } }
        public int PeerCount { get { lock (gate) return peers.Count; } }
        public bool Connected { get { lock (gate) return state == "joined"; } }
        public bool AccountsAvailable { get { lock (gate) return accountsAvailable; } }
        public bool AccountsRequired { get { lock (gate) return accountsRequired; } }
        public bool TransportReady { get { lock (gate) return transportReady; } }
        public bool AccountAuthenticated { get { lock (gate) return accountAuthenticated; } }
        public string AccountName { get { lock (gate) return accountName; } }

        public string RequestAccount(string operation, string username = "", string password = "", string session = "")
        {
            if (operation != "register" && operation != "login" && operation != "resume" && operation != "link_code" && operation != "profile" && operation != "logout") return "";
            lock (gate)
            {
                if (accountRequests.Count >= 8) return "";
                string request = (++accountRequestId).ToString(System.Globalization.CultureInfo.InvariantCulture);
                var message = Protocol.Message("account"); message["operation"] = operation; message["request"] = request;
                if (operation == "register" || operation == "login") { message["username"] = username ?? ""; message["password"] = password ?? ""; }
                else message["session"] = session ?? "";
                accountRequests.Enqueue(message); return request;
            }
        }

        public void SetAccountSession(string session) { lock (gate) accountSession = session ?? ""; }

        public Dictionary<string, object> TakeAccount()
        { lock (gate) return accountResponses.Count == 0 ? null : accountResponses.Dequeue(); }

        public Peer[] Snapshot()
        { lock (gate) { var result = new Peer[peers.Count]; peers.Values.CopyTo(result, 0); return result; } }

        public void Start()
        {
            lock (gate)
            {
                if (started) return;
                started = true;
                if (!settings.AutoConnect) { state = "disabled"; return; }
                running = true;
                worker = new Thread(Run) { IsBackground = true, Name = "ReaveCommunity.Client" };
                worker.Start();
            }
        }

        public void Stop()
        {
            lock (gate) { if (!started) return; running = false; }
            stopEvent.Set();
            if (worker != null && worker.IsAlive) worker.Join(750);
            CloseSocket();
            lock (gate) { state = "stopped"; peers.Clear(); identifier = 0; }
        }

        public void UpdatePose(Pose pose)
        { if (pose.IsValid()) lock (gate) { latestPose = pose; hasPose = true; } }

        public void QueueDiagnostic(Dictionary<string, object> data)
        {
            if (data == null) return;
            string type = Protocol.GetString(data, "type"); if (type != "game_log" && type != "error" && type != "outbound") return;
            string message = Protocol.GetString(data, "message"); if (string.IsNullOrWhiteSpace(message)) return;
            string level = Protocol.GetString(data, "level", "info"); if (level != "warning" && level != "error") level = "info";
            string source = Protocol.GetString(data, "source", "game"); if (source != "client") source = "game";
            var value = GameDiagnostics.GameEvent(type, level, message);
            value["source"] = source;
            string trace = Protocol.GetString(data, "trace_id"); if (trace.Length > 0) value["trace_id"] = trace.Length > 120 ? trace.Substring(0, 120) : trace;
            bool urgent = level == "error" || type == "error" || trace.Length > 0, dropped = false;
            lock (gate)
            {
                Queue<Dictionary<string, object>> queue = urgent ? urgentDiagnostics : diagnostics;
                if (queue.Count >= DiagnosticLimit)
                {
                    queue.Dequeue();
                    if (!diagnosticsWarned) { diagnosticsWarned = true; dropped = true; }
                }
                queue.Enqueue(value);
            }
            if (dropped) warning("Game diagnostics queue is full; older diagnostics were dropped.");
        }

        private void FlushDiagnostics(NetworkStream stream, ref DateTime last)
        {
            if ((DateTime.UtcNow - last).TotalMilliseconds < 750) return;
            Dictionary<string, object> value = null;
            lock (gate)
            {
                if (urgentDiagnostics.Count > 0) value = urgentDiagnostics.Dequeue();
                else if (diagnostics.Count > 0) value = diagnostics.Dequeue();
            }
            if (value == null) return;
            last = DateTime.UtcNow;
            var message = Protocol.Message("event"); message["event"] = value; Write(stream, message);
        }

        private void Run()
        {
            int failures = 0;
            while (running)
            {
                bool joined = false;
                SetState("connecting", "");
                try { joined = Session(); }
                catch (Exception error)
                {
                    joined = Connected;
                    if (running) SetState("reconnecting", SafeError(error));
                }
                finally { ClearConnection(); }
                if (!running) break;
                if (joined) failures = 0; else failures = Math.Min(failures + 1, 3);
                int delay = Math.Min(30, settings.ReconnectSeconds * (int)Math.Pow(2, failures));
                if (state != "reconnecting") SetState("reconnecting", "connection closed");
                if (stopEvent.WaitOne(delay * 1000)) break;
            }
        }

        private bool Session()
        {
            var client = new TcpClient { NoDelay = true };
            lock (socketGate) socket = client;
            bool joined = false;
            try
            {
                Task connect = client.ConnectAsync(settings.Host, settings.Port);
                if (!connect.Wait(5000)) throw new TimeoutException("connection timed out");
                connect.GetAwaiter().GetResult();
                if (!running) return false;
                var stream = client.GetStream(); stream.WriteTimeout = 5000;
                var reader = new FrameReader(utf8);
                DateTime start = DateTime.UtcNow, lastPing = DateTime.UtcNow, lastPose = DateTime.MinValue, lastDiagnostic = DateTime.MinValue;
                bool hello = false, events = false, required = false, available = false, autoResume = false;
                string nonce = "";
                while (running)
                {
                    string frame = reader.Read(stream, client);
                    if (frame != null)
                    {
                        Dictionary<string, object> message = Json.ParseObject(frame);
                        string type = Protocol.GetString(message, "type");
                        if (type == "hello")
                        {
                            if (hello) throw new IOException("duplicate hello");
                            if (Protocol.GetInt(message, "protocol") != Protocol.Version) throw new IOException("protocol mismatch (server and client versions differ)");
                            nonce = Protocol.GetString(message, "nonce");
                            if (nonce.Length != 32) throw new IOException("invalid server challenge");
                            object capability; available = message.TryGetValue("accounts", out capability) && capability is bool && (bool)capability;
                            required = available && message.TryGetValue("accounts_required", out capability) && capability is bool && (bool)capability;
                            string saved;
                            lock (gate) { accountsAvailable = available; accountsRequired = required; transportReady = true; accountAuthenticated = false; accountName = ""; saved = accountSession; }
                            hello = true;
                            if (available && !string.IsNullOrEmpty(saved)) { autoResume = true; RequestAccount("resume", "", "", saved); }
                            if (!required) SendJoin(stream, nonce);
                            else SetState("login", "");
                        }
                        else if (type == "welcome")
                        {
                            if (!hello) throw new IOException("welcome before hello");
                            int id = Protocol.GetInt(message, "id"); if (id <= 0) throw new IOException("invalid welcome ID");
                            object capability; events = message.TryGetValue("events", out capability) && capability is bool && (bool)capability;
                            lock (gate)
                            {
                                identifier = id; peers.Clear(); object list;
                                if (message.TryGetValue("players", out list)) foreach (Peer peer in Protocol.ReadPeers(list)) if (peer.Id != id) peers[peer.Id] = peer;
                            }
                            joined = true; SetState("joined", "");
                            log("Connected to " + settings.Host + ":" + settings.Port + " as #" + id + " in room " + settings.Room + ".");
                            if (settings.Diagnostics && !string.Equals(Environment.GetEnvironmentVariable("REAVE_LAUNCHER_LOGS"), "1", StringComparison.Ordinal))
                            {
                                if (events) log("Game diagnostics: forwarding through the community relay; Discord delivery depends on the bot and private channel setup.");
                                else warning("Game diagnostics: relay forwarding is unavailable or disabled. Update the relay and check its Discord event receiver; logs remain local.");
                            }
                        }
                        else if (type == "account")
                        {
                            string request = Protocol.GetString(message, "request"), operation;
                            lock (gate) { if (!accountPending.TryGetValue(request, out operation)) operation = ""; else accountPending.Remove(request); }
                            if (operation.Length == 0) continue;
                            message["operation"] = operation;
                            bool ok = message.TryGetValue("ok", out object success) && success is bool && (bool)success;
                            if (ok && (operation == "register" || operation == "login" || operation == "resume"))
                            {
                                var result = message.TryGetValue("result", out object data) ? data as IDictionary<string, object> : null;
                                if (result != null)
                                {
                                    lock (gate) { accountAuthenticated = true; accountName = Protocol.GetString(result, "username"); }
                                    if (required && !joined) SendJoin(stream, nonce);
                                }
                            }
                            if (ok && operation == "logout") lock (gate) { accountAuthenticated = false; accountName = ""; }
                            lock (gate) if (accountResponses.Count < 32) accountResponses.Enqueue(message);
                            if (!ok && operation == "resume" && autoResume) autoResume = false;
                        }
                        else if (type == "joined")
                        {
                            object player; if (message.TryGetValue("player", out player) && player is IDictionary<string, object>)
                            {
                                Peer peer = Protocol.ReadPeer((IDictionary<string, object>)player); if (peer != null && peer.Id != Id) { lock (gate) peers[peer.Id] = peer; log(peer.Name + " joined (#" + peer.Id + ")."); }
                            }
                        }
                        else if (type == "left")
                        {
                            int id = Protocol.GetInt(message, "id"); string name = Protocol.GetString(message, "name"); lock (gate) peers.Remove(id);
                            if (id > 0) log((name.Length == 0 ? "Peer" : name) + " left (#" + id + ").");
                        }
                        else if (type == "pose")
                        {
                            Peer peer = Protocol.ReadPeer(message); if (peer != null && peer.Id != Id) { lock (gate) peers[peer.Id] = peer; }
                        }
                        else if (type == "ping") { Write(stream, Protocol.Message("pong")); }
                        else if (type == "pong") { }
                        else if (type == "error") { string reason = Protocol.GetString(message, "reason", "unknown server error"); throw new IOException("server: " + reason); }
                        else if (type.Length != 0) { warning("Ignored unknown server message: " + type); }
                    }
                    if (hello) FlushAccounts(stream, nonce, available);
                    if (!joined && !required && (DateTime.UtcNow - start).TotalSeconds >= 10) throw new TimeoutException("server did not accept the join within 10 seconds");
                    if (hello && (joined || required) && (DateTime.UtcNow - lastPing).TotalSeconds >= 8) { Write(stream, Protocol.Message("ping")); lastPing = DateTime.UtcNow; }
                    if (joined)
                    {
                        if (events && settings.Diagnostics) FlushDiagnostics(stream, ref lastDiagnostic);
                        if ((DateTime.UtcNow - lastPose).TotalMilliseconds >= 1000.0 / settings.SendHz)
                        {
                            Pose pose; bool send; lock (gate) { pose = latestPose; send = hasPose; }
                            if (send)
                            {
                                var message = Protocol.Message("pose"); message["scene"] = pose.Scene ?? "";
                                message["x"] = pose.X; message["y"] = pose.Y; message["z"] = pose.Z;
                                message["qx"] = pose.Qx; message["qy"] = pose.Qy; message["qz"] = pose.Qz; message["qw"] = pose.Qw;
                                Write(stream, message); lastPose = DateTime.UtcNow;
                            }
                        }
                    }
                    if (frame == null) stopEvent.WaitOne(20);
                }
                if (joined) try { Write(stream, Protocol.Message("leave")); } catch (Exception) { }
                return joined;
            }
            finally
            {
                try { client.Close(); } catch (Exception) { }
                lock (socketGate) if (ReferenceEquals(socket, client)) socket = null;
            }
        }

        private void SendJoin(NetworkStream stream, string nonce)
        {
            var join = Protocol.Message("join"); join["protocol"] = Protocol.Version; join["name"] = settings.Name.Trim(); join["room"] = settings.Room; join["version"] = Protocol.ClientVersion;
            if (!string.IsNullOrEmpty(settings.Token)) join["proof"] = Protocol.Proof(settings.Token, nonce);
            Write(stream, join);
        }

        private void FlushAccounts(NetworkStream stream, string nonce, bool available)
        {
            Dictionary<string, object> message = null;
            lock (gate) if (accountRequests.Count > 0) message = accountRequests.Dequeue();
            if (message == null) return;
            string operation = Protocol.GetString(message, "operation"), request = Protocol.GetString(message, "request");
            if (!available)
            {
                var response = Protocol.Message("account"); response["request"] = request; response["operation"] = operation; response["ok"] = false; response["error"] = "accounts_disabled"; response["message"] = "This relay does not support accounts. Update the relay to use the login screen.";
                lock (gate) if (accountResponses.Count < 32) accountResponses.Enqueue(response);
                return;
            }
            if (!string.IsNullOrEmpty(settings.Token)) message["proof"] = Protocol.Proof(settings.Token, nonce);
            lock (gate) accountPending[request] = operation;
            try { Write(stream, message); }
            catch (Exception) { lock (gate) accountPending.Remove(request); throw; }
        }

        private void Write(NetworkStream stream, Dictionary<string, object> message)
        {
            string text = Json.Stringify(message) + "\n"; byte[] bytes = utf8.GetBytes(text);
            if (bytes.Length > Protocol.MaxFrame) throw new IOException("outgoing frame is too large");
            stream.Write(bytes, 0, bytes.Length);
        }

        private void SetState(string value, string error)
        {
            bool changed; lock (gate) { changed = state != value || lastError != error; state = value; lastError = error ?? ""; }
            if (changed && value == "connecting") log("Connecting to " + settings.Host + ":" + settings.Port + "...");
            if (changed && value == "reconnecting" && !string.IsNullOrEmpty(error)) warning("Disconnected: " + error + ". Retrying.");
        }

        private void ClearConnection()
        {
            lock (gate)
            {
                identifier = 0; peers.Clear(); transportReady = false; accountsAvailable = false; accountsRequired = false; accountAuthenticated = false; accountName = "";
                foreach (KeyValuePair<string, string> item in accountPending)
                {
                    var response = Protocol.Message("account"); response["request"] = item.Key; response["operation"] = item.Value; response["ok"] = false; response["error"] = "disconnected"; response["message"] = "The relay disconnected. Please try again.";
                    if (accountResponses.Count < 32) accountResponses.Enqueue(response);
                }
                accountPending.Clear();
            }
        }
        private void CloseSocket() { lock (socketGate) { if (socket != null) try { socket.Close(); } catch (Exception) { } } }
        private static string SafeError(Exception error)
        {
            if (error is AggregateException && error.InnerException != null) error = error.InnerException;
            return error.Message ?? error.GetType().Name;
        }

        private sealed class FrameReader
        {
            private readonly UTF8Encoding encoding;
            private readonly byte[] buffer = new byte[Protocol.MaxFrame + 1];
            private int length;
            public FrameReader(UTF8Encoding encoding) { this.encoding = encoding; }

            public string Read(NetworkStream stream, TcpClient client)
            {
                int newline = Array.IndexOf(buffer, (byte)'\n', 0, length);
                if (newline < 0)
                {
                    if (length >= Protocol.MaxFrame) throw new IOException("incoming frame is too large");
                    if (!stream.DataAvailable)
                    {
                        if (client.Client.Poll(0, SelectMode.SelectRead) && client.Client.Available == 0) throw new IOException("connection closed");
                        return null;
                    }
                    int read = stream.Read(buffer, length, buffer.Length - length);
                    if (read == 0) throw new IOException("connection closed");
                    length += read; newline = Array.IndexOf(buffer, (byte)'\n', 0, length);
                    if (newline < 0) { if (length >= Protocol.MaxFrame) throw new IOException("incoming frame is too large"); return null; }
                }
                if (newline + 1 > Protocol.MaxFrame) throw new IOException("incoming frame is too large");
                string frame = encoding.GetString(buffer, 0, newline);
                int consumed = newline + 1; Array.Copy(buffer, consumed, buffer, 0, length - consumed); length -= consumed;
                return frame;
            }
        }
    }
}
