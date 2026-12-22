using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;

namespace ReaveCommunity.Client
{
    public sealed class AccountStorage
    {
        private readonly string path, host;
        private readonly int port;
        private readonly Action<string> warning;
        public string Username = "", Session = "";

        public AccountStorage(string path, string host, int port, Action<string> warning = null)
        { this.path = path; this.host = (host ?? "").Trim().ToLowerInvariant(); this.port = port; this.warning = warning ?? delegate { }; Load(); }

        public static string DefaultPath()
        {
            string path = Environment.GetEnvironmentVariable("REAVE_SESSION_FILE");
            if (!string.IsNullOrWhiteSpace(path)) return path;
            return Path.Combine(Path.GetDirectoryName(Settings.ConfigPath()), "session.json");
        }

        private void Load()
        {
            try
            {
                if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return;
                var data = Json.ParseObject(File.ReadAllText(path));
                if (!string.Equals(Protocol.GetString(data, "host"), host, StringComparison.OrdinalIgnoreCase) || Protocol.GetInt(data, "port") != port) return;
                Username = Protocol.GetString(data, "username"); Session = Protocol.GetString(data, "session");
                if (Username.Length > 24 || Session.Length > 128) { Username = ""; Session = ""; }
            }
            catch (Exception) { Username = ""; Session = ""; warning("Could not read the saved community session; log in again."); }
        }

        public void Save(string username, string session)
        {
            Username = username ?? ""; Session = session ?? "";
            if (string.IsNullOrWhiteSpace(path)) return;
            string temporary = path + ".tmp";
            try
            {
                string directory = Path.GetDirectoryName(path); if (!string.IsNullOrWhiteSpace(directory)) Directory.CreateDirectory(directory);
                var data = new Dictionary<string, object>(StringComparer.Ordinal) { { "host", host }, { "port", port }, { "username", Username }, { "session", Session } };
                File.WriteAllText(temporary, Json.Stringify(data) + "\n", new UTF8Encoding(false));
                if (File.Exists(path)) File.Replace(temporary, path, null); else File.Move(temporary, path);
            }
            catch (Exception) { try { if (File.Exists(temporary)) File.Delete(temporary); } catch (Exception) { } warning("Could not save the community session. Your account is saved on the relay, but you may need to log in again."); }
        }

        public void Clear()
        {
            Username = ""; Session = "";
            if (string.IsNullOrWhiteSpace(path)) return;
            try { if (File.Exists(path)) File.Delete(path); } catch (Exception) { warning("Could not remove the saved community session."); }
        }
    }

    public sealed class AccountItem
    {
        public string Id, Text, Kind;
        public float X, Y, Width, Height;
        public bool Selected;
        public AccountItem(string id, string text, string kind, float x, float y, float width, float height, bool selected = false)
        { Id = id; Text = text; Kind = kind; X = x; Y = y; Width = width; Height = height; Selected = selected; }
    }

    public sealed class AccountScreen
    {
        public const int Width = 760, Height = 660;
        private readonly CommunityClient client;
        private readonly AccountStorage storage;
        private string pending = "", unavailable = "", hover = "";
        private DateTime pendingAt, lastProfile;
        private bool initialResume, shift;
        public bool Visible = true, Remember = true, SignedIn, Busy, Error;
        public string Mode = "login", Username = "", Password = "", Confirm = "", Focus = "username", Message = "", DiscordId = "", DiscordName = "", LinkCode = "", Session = "";
        public double LinkExpires;

        public AccountScreen(CommunityClient client, AccountStorage storage = null)
        {
            this.client = client; this.storage = storage;
            if (storage != null) { Username = storage.Username; Session = storage.Session; }
            if (client != null && !string.IsNullOrEmpty(Session)) { client.SetAccountSession(Session); initialResume = true; }
        }

        public string Hover { get { return hover; } set { hover = value ?? ""; } }

        public void Toggle() { Visible = !Visible; }
        public void Open() { Visible = true; }

        public void Poll()
        {
            if (client == null) return;
            Dictionary<string, object> response;
            while ((response = client.TakeAccount()) != null) Receive(response);
            if (client.TransportReady && !client.AccountsAvailable)
            {
                if (unavailable != "disabled") { unavailable = "disabled"; if (!SignedIn) { Message = "This relay does not support accounts. Update the relay, or continue as a guest."; Error = true; } }
            }
            else if (!client.TransportReady) unavailable = "";
            if (pending.Length > 0 && (DateTime.UtcNow - pendingAt).TotalSeconds > 15)
            { pending = ""; Busy = false; Message = "The relay did not respond. Check the connection and try again."; Error = true; }
            if (LinkCode.Length > 0 && LinkExpires > 0 && DateTimeOffset.UtcNow.ToUnixTimeSeconds() >= LinkExpires)
            { LinkCode = ""; Message = "The Discord link code expired. Generate a new one."; Error = true; }
            if (SignedIn && LinkCode.Length > 0 && !Busy && (DateTime.UtcNow - lastProfile).TotalSeconds >= 4)
            { lastProfile = DateTime.UtcNow; Request("profile"); }
        }

        public bool Click(string action)
        {
            if (string.IsNullOrEmpty(action)) return false;
            if (action == "open") { Open(); return true; }
            if (action == "close" || action == "guest") { if (client != null && client.AccountsRequired && !SignedIn) return false; Visible = false; return true; }
            if (action == "username" || action == "password" || action == "confirm") { Focus = action; return true; }
            if (action == "remember") { Remember = !Remember; if (!Remember && storage != null) storage.Clear(); return true; }
            if (action == "switch") { if (Busy) return false; Mode = Mode == "login" ? "register" : "login"; Password = ""; Confirm = ""; Message = ""; Error = false; Focus = "username"; return true; }
            if (action == "login" || action == "register") { Submit(action); return true; }
            if (action == "discord") { Request("link_code"); return true; }
            if (action == "refresh") { Request("profile"); return true; }
            if (action == "logout") { if (Session.Length > 0) Request("logout"); else LogoutLocal(); return true; }
            if (action == "shift") { shift = !shift; return true; }
            if (action == "backspace") { Backspace(); return true; }
            if (action.StartsWith("key:", StringComparison.Ordinal))
            {
                string key = action.Substring(4); if (key == "space") key = " ";
                if (key.Length == 1) { char c = key[0]; if (shift && c >= 'a' && c <= 'z') c = char.ToUpperInvariant(c); Type(c); if (shift) shift = false; }
                return true;
            }
            return false;
        }

        public void Type(char value)
        {
            if (value < 32 || value == 127 || Mode == "account") return;
            if (Focus == "username") { if (Username.Length < 24 && IsUsernameChar(value)) Username += value; }
            else if (Focus == "password") { if (Password.Length < 128) Password += value; }
            else if (Focus == "confirm") { if (Confirm.Length < 128) Confirm += value; }
        }

        public void Backspace()
        {
            if (Focus == "username" && Username.Length > 0) Username = Username.Substring(0, Username.Length - 1);
            else if (Focus == "password" && Password.Length > 0) Password = Password.Substring(0, Password.Length - 1);
            else if (Focus == "confirm" && Confirm.Length > 0) Confirm = Confirm.Substring(0, Confirm.Length - 1);
        }

        public void SetField(string field, string value)
        {
            if (value == null) value = "";
            if (field == "username") Username = value.Length > 24 ? value.Substring(0, 24) : value;
            else if (field == "password") Password = value.Length > 128 ? value.Substring(0, 128) : value;
            else if (field == "confirm") Confirm = value.Length > 128 ? value.Substring(0, 128) : value;
        }

        public void Submit(string operation)
        {
            if (Busy) return;
            if (client != null && client.TransportReady && !client.AccountsAvailable) { Message = "This relay does not support accounts. Update the relay."; Error = true; return; }
            if (Username.Length < 3 || Username.Length > 24) { Message = "Use 3-24 letters, numbers, dots, underscores or dashes."; Error = true; Focus = "username"; return; }
            foreach (char c in Username) if (!IsUsernameChar(c)) { Message = "Use letters, numbers, dots, underscores or dashes for your username."; Error = true; Focus = "username"; return; }
            if (Password.Length < 8 || Password.Length > 128) { Message = "Password must be 8-128 characters."; Error = true; Focus = "password"; return; }
            if (operation == "register" && Password != Confirm) { Message = "Passwords do not match."; Error = true; Focus = "confirm"; return; }
            initialResume = false; Request(operation);
        }

        private void Request(string operation)
        {
            if (client == null || Busy) return;
            if (operation == "profile" || operation == "link_code" || operation == "logout")
            { if (Session.Length == 0) { Message = "Log in before linking Discord."; Error = true; return; } }
            string request = client.RequestAccount(operation, Username, Password, Session);
            if (string.IsNullOrEmpty(request)) { Message = "The relay is busy. Please try again."; Error = true; return; }
            pending = request; pendingAt = DateTime.UtcNow; Busy = true; Error = false;
            if (operation != "profile") Message = operation == "link_code" ? "Generating a Discord link code..." : operation == "logout" ? "Logging out..." : "Contacting the community relay...";
        }

        private void Receive(Dictionary<string, object> message)
        {
            string operation = Protocol.GetString(message, "operation"), request = Protocol.GetString(message, "request");
            if (operation.Length == 0) return;
            if (pending.Length > 0 && request != pending && !(operation == "resume" && initialResume)) return;
            if (request == pending) { pending = ""; Busy = false; }
            bool ok = message.TryGetValue("ok", out object value) && value is bool && (bool)value;
            if (!ok)
            {
                string error = Protocol.GetString(message, "error");
                if (operation == "resume" && (error == "invalid_session" || error == "accounts_disabled"))
                { if (error == "invalid_session") { Session = ""; if (storage != null) storage.Clear(); if (client != null) client.SetAccountSession(""); } initialResume = false; if (error == "accounts_disabled") return; }
                if (operation == "profile" && error == "invalid_session") { LogoutLocal(); Message = "Your saved session expired. Log in again."; Error = true; return; }
                if (operation == "profile") return;
                Message = Protocol.GetString(message, "message", "The relay could not complete that request."); Error = true; return;
            }
            var result = message.TryGetValue("result", out object data) ? data as IDictionary<string, object> : null;
            if (operation == "register" || operation == "login" || operation == "resume")
            {
                if (result == null) return;
                string session = Protocol.GetString(result, "session"); if (session.Length > 0) Session = session;
                Username = Protocol.GetString(result, "username", Username); DiscordId = Protocol.GetString(result, "discord_id"); DiscordName = Protocol.GetString(result, "discord_name");
                SignedIn = true; Mode = "account"; Password = ""; Confirm = ""; Message = operation == "register" ? "Account created and saved." : "Signed in. Your community account is saved."; Error = false;
                if (client != null) client.SetAccountSession(Session);
                if (Remember && storage != null) storage.Save(Username, Session);
                if (operation == "resume" && initialResume) Visible = false;
                initialResume = false;
            }
            else if (operation == "link_code")
            {
                if (result == null) return;
                LinkCode = Protocol.GetString(result, "code"); LinkExpires = Protocol.GetDouble(result, "expires_at"); lastProfile = DateTime.UtcNow;
                Message = "Use /link in Discord or DM the bot: !link " + LinkCode; Error = false;
            }
            else if (operation == "profile")
            {
                if (result == null) return;
                DiscordId = Protocol.GetString(result, "discord_id"); DiscordName = Protocol.GetString(result, "discord_name");
                if (DiscordId.Length > 0) { LinkCode = ""; Message = "Discord linked to your account."; Error = false; }
            }
            else if (operation == "logout") { LogoutLocal(); Message = "Logged out. Your account is still saved on the relay."; Error = false; }
        }

        private void LogoutLocal()
        {
            SignedIn = false; Session = ""; DiscordId = ""; DiscordName = ""; LinkCode = ""; Mode = "login"; Password = ""; Confirm = ""; Focus = "username"; Visible = true;
            if (storage != null) storage.Clear(); if (client != null) client.SetAccountSession("");
        }

        public AccountItem[] Items()
        {
            var items = new List<AccountItem>();
            if (!Visible) { items.Add(new AccountItem("open", "Account", "button", 8, 8, 164, 40)); return items.ToArray(); }
            items.Add(new AccountItem("title", "REAVE COMMUNITY", "title", 28, 18, 704, 36));
            items.Add(new AccountItem("subtitle", "Community account | not the original Alta login", "muted", 28, 58, 704, 22));
            string status = Message;
            if (status.Length == 0 && client != null && !client.TransportReady) status = "Connecting to the community relay...";
            if (status.Length == 0 && initialResume && client != null && client.TransportReady) status = "Restoring your saved community session...";
            if (status.Length == 0 && client != null && client.TransportReady && !client.AccountsAvailable) status = "This relay does not support accounts. Update the relay.";
            if (status.Length == 0) status = Mode == "account" ? "Your account is saved on the community relay." : "Create an account or log in to continue.";
            items.Add(new AccountItem("status", status, Error ? "error" : "status", 28, 88, 704, 38));
            if (Mode == "account")
            {
                items.Add(new AccountItem("account-name", "Signed in as " + Username, "label", 28, 142, 704, 36));
                items.Add(new AccountItem("discord-status", DiscordId.Length > 0 ? "Discord linked: " + (DiscordName.Length > 0 ? DiscordName : "connected") : "Discord: not linked", "label", 28, 190, 704, 34));
                if (LinkCode.Length > 0)
                {
                    items.Add(new AccountItem("code", LinkCode, "code", 28, 238, 704, 48));
                    items.Add(new AccountItem("instructions", "In Discord: /link, or DM the bot !link " + LinkCode, "label", 28, 292, 704, 30));
                    items.Add(new AccountItem("expiry", "Code expires in 10 minutes. Do not share it publicly.", "muted", 28, 326, 704, 24));
                }
                else items.Add(new AccountItem("instructions", "Generate a one-time code, then use /link in Discord.", "label", 28, 250, 704, 34));
                items.Add(new AccountItem("discord", DiscordId.Length > 0 ? "Relink Discord" : "Generate code", "button", 28, 372, 220, 48));
                items.Add(new AccountItem("refresh", "Refresh status", "button", 260, 372, 220, 48));
                items.Add(new AccountItem("close", "Close", "button", 492, 372, 240, 48));
                items.Add(new AccountItem("logout", "Log out", "button", 28, 438, 220, 48));
                items.Add(new AccountItem("footer", "VR: look at a button and wait, or use the trigger. F8 reopens on PC.", "muted", 28, 570, 704, 32));
                return items.ToArray();
            }
            items.Add(new AccountItem("username-label", "USERNAME", "label", 28, 132, 704, 20));
            items.Add(new AccountItem("username", Username.Length == 0 ? "Enter username" : Username, "field", 28, 154, 704, 38, Focus == "username"));
            items.Add(new AccountItem("password-label", "PASSWORD", "label", 28, 198, 704, 20));
            items.Add(new AccountItem("password", Password.Length == 0 ? "At least 8 characters" : Mask(Password), "field", 28, 220, 704, 38, Focus == "password"));
            if (Mode == "register")
            {
                items.Add(new AccountItem("confirm-label", "CONFIRM PASSWORD", "label", 28, 264, 440, 20));
                items.Add(new AccountItem("confirm", Confirm.Length == 0 ? "Repeat password" : Mask(Confirm), "field", 28, 286, 440, 38, Focus == "confirm"));
            }
            else items.Add(new AccountItem("remember", (Remember ? "[x]" : "[ ]") + " Remember me on this PC", "button", 28, 276, 310, 42, Remember));
            items.Add(new AccountItem(Mode, Busy ? "Please wait..." : Mode == "login" ? "Log in" : "Create account", "primary", 28, 338, 220, 46));
            items.Add(new AccountItem("switch", Mode == "login" ? "Create account" : "Back to login", "button", 260, 338, 220, 46));
            if (client == null || !client.AccountsRequired || SignedIn) items.Add(new AccountItem("guest", "Continue as guest", "button", 492, 338, 240, 46));
            else items.Add(new AccountItem("required", "Account required", "muted", 492, 350, 240, 28));
            if (Mode == "register") items.Add(new AccountItem("remember", (Remember ? "[x]" : "[ ]") + " Remember me", "button", 492, 286, 240, 38, Remember));
            string[] rows = { "1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm", "!@#$%&*?._-" };
            float[] y = { 402, 446, 490, 534, 578 };
            for (int row = 0; row < rows.Length; row++)
            {
                string keys = rows[row]; float x = 28;
                for (int index = 0; index < keys.Length; index++)
                {
                    char c = keys[index]; string key = c.ToString(); if (shift && c >= 'a' && c <= 'z') key = char.ToUpperInvariant(c).ToString();
                    items.Add(new AccountItem("key:" + c, key, "key", x, y[row], 52, 34)); x += 60;
                }
                if (row == 2) items.Add(new AccountItem("backspace", "Back", "key", 568, y[row], 72, 34));
                if (row == 3) { items.Add(new AccountItem("shift", shift ? "SHIFT ON" : "Shift", "key", 448, y[row], 96, 34)); items.Add(new AccountItem("key:space", "Space", "key", 552, y[row], 88, 34)); }
            }
            items.Add(new AccountItem("hint", "VR: look at a key and wait, or use the trigger. F8 reopens on PC.", "muted", 28, 626, 704, 22));
            return items.ToArray();
        }

        private static string Mask(string value) { return new string('*', Math.Min(28, value.Length)) + (value.Length > 28 ? "..." : ""); }
        private static bool IsUsernameChar(char c) { return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '_' || c == '-' || c == '.'; }
    }
}
