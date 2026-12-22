using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;

namespace ReaveCommunity.Client
{
    public sealed class Settings
    {
        public string Host = "127.0.0.1";
        public int Port = 7777;
        public string Room = "lobby";
        public string Name = "Player";
        public string Token = "";
        public bool AutoConnect = true;
        public int SendHz = 10;
        public int ReconnectSeconds = 5;
        public bool ShowMarkers = true;
        public bool SceneIsolation = true;
        public bool ShowHud = true;
        public bool DesktopMode = false;
        public bool CommunityOnly = true;
        public bool Diagnostics = true;

        public static string ConfigPath()
        {
            string overridePath = Environment.GetEnvironmentVariable("REAVE_CLIENT_CONFIG");
            if (!string.IsNullOrWhiteSpace(overridePath)) return overridePath;
            try
            {
                Assembly loader = Assembly.Load("MelonLoader");
                Type environment = loader.GetType("MelonLoader.Utils.MelonEnvironment", false) ?? loader.GetType("MelonLoader.MelonEnvironment", false);
                PropertyInfo property = environment == null ? null : environment.GetProperty("UserDataDirectory", BindingFlags.Public | BindingFlags.Static);
                if (property != null)
                {
                    string value = property.GetValue(null, null) as string;
                    if (!string.IsNullOrWhiteSpace(value)) return Path.Combine(value, "ReaveCommunity", "config.json");
                }
            }
            catch (Exception) { }
            return Path.Combine(GameDiagnostics.GameDirectory(), "UserData", "ReaveCommunity", "config.json");
        }

        public static Settings Load(string path, Action<string> warning)
        {
            var settings = new Settings();
            try
            {
                if (!File.Exists(path))
                {
                    string directory = Path.GetDirectoryName(path);
                    if (!string.IsNullOrWhiteSpace(directory)) Directory.CreateDirectory(directory);
                    File.WriteAllText(path, DefaultJson(), new System.Text.UTF8Encoding(false));
                }
                else
                {
                    Dictionary<string, object> data = Json.ParseObject(File.ReadAllText(path));
                    ValidateTypes(data);
                    settings.Host = Protocol.GetString(data, "host", settings.Host);
                    settings.Port = Protocol.GetInt(data, "port", settings.Port);
                    settings.Room = Protocol.GetString(data, "room", settings.Room);
                    settings.Name = Protocol.GetString(data, "name", settings.Name);
                    settings.Token = Protocol.GetString(data, "token", settings.Token);
                    settings.AutoConnect = GetBool(data, "auto_connect", settings.AutoConnect);
                    settings.SendHz = Protocol.GetInt(data, "send_hz", settings.SendHz);
                    settings.ReconnectSeconds = Protocol.GetInt(data, "reconnect_seconds", settings.ReconnectSeconds);
                    settings.ShowMarkers = GetBool(data, "show_markers", settings.ShowMarkers);
                    settings.SceneIsolation = GetBool(data, "scene_isolation", settings.SceneIsolation);
                    settings.ShowHud = GetBool(data, "show_hud", settings.ShowHud);
                    settings.DesktopMode = GetBool(data, "desktop_mode", settings.DesktopMode);
                    settings.CommunityOnly = GetBool(data, "community_only", settings.CommunityOnly);
                    settings.Diagnostics = GetBool(data, "diagnostics", settings.Diagnostics);
                }
            }
            catch (Exception error)
            {
                if (warning != null) warning("Could not read " + path + ": " + error.Message + ". Automatic connection disabled.");
                settings.AutoConnect = false;
            }
            string host = Environment.GetEnvironmentVariable("REAVE_HOST"); if (!string.IsNullOrWhiteSpace(host)) settings.Host = host;
            string port = Environment.GetEnvironmentVariable("REAVE_PORT"); int parsedPort; if (int.TryParse(port, out parsedPort)) settings.Port = parsedPort;
            string room = Environment.GetEnvironmentVariable("REAVE_ROOM"); if (!string.IsNullOrWhiteSpace(room)) settings.Room = room;
            string name = Environment.GetEnvironmentVariable("REAVE_NAME"); if (!string.IsNullOrWhiteSpace(name)) settings.Name = name;
            string token = Environment.GetEnvironmentVariable("REAVE_TOKEN"); if (!string.IsNullOrEmpty(token)) settings.Token = token;
            settings.DesktopMode = DesktopControls.Boolean(Environment.GetEnvironmentVariable("REAVE_DESKTOP"), settings.DesktopMode);
            settings.CommunityOnly = DesktopControls.Boolean(Environment.GetEnvironmentVariable("REAVE_COMMUNITY_ONLY"), settings.CommunityOnly);
            settings.Diagnostics = DesktopControls.Boolean(Environment.GetEnvironmentVariable("REAVE_DIAGNOSTICS"), settings.Diagnostics);
            if (!settings.Validate(out string reason))
            {
                if (warning != null) warning("Invalid client configuration: " + reason + ". Automatic connection disabled.");
                settings.AutoConnect = false;
            }
            return settings;
        }

        public bool Validate(out string reason)
        {
            reason = "";
            if (string.IsNullOrWhiteSpace(Host) || Host.IndexOf("://", StringComparison.Ordinal) >= 0 || Host.Length > 253 || HasControl(Host)) reason = "host must be a hostname or IP without a scheme";
            else if (Port < 1 || Port > 65535) reason = "port must be 1-65535";
            else if (!ValidRoom(Room)) reason = "room must be 1-32 letters, digits, underscores or dashes";
            else if (string.IsNullOrWhiteSpace(Name) || Name.Trim().Length > 24 || HasControl(Name)) reason = "name must be 1-24 visible characters";
            else if (Token != null && Token.Length > 128) reason = "token must be at most 128 characters";
            else if (SendHz < 1 || SendHz > 30) reason = "send_hz must be 1-30";
            else if (ReconnectSeconds < 1 || ReconnectSeconds > 60) reason = "reconnect_seconds must be 1-60";
            return reason.Length == 0;
        }

        private static void ValidateTypes(IDictionary<string, object> data)
        {
            string[] strings = { "host", "room", "name", "token" }; foreach (string key in strings) if (data.ContainsKey(key) && !(data[key] is string)) throw new FormatException(key + " must be a string");
            string[] integers = { "port", "send_hz", "reconnect_seconds" }; foreach (string key in integers) if (data.ContainsKey(key) && (!(data[key] is double) || (double)data[key] != Math.Truncate((double)data[key]))) throw new FormatException(key + " must be an integer");
            string[] booleans = { "auto_connect", "show_markers", "scene_isolation", "show_hud", "desktop_mode", "community_only", "diagnostics" }; foreach (string key in booleans) if (data.ContainsKey(key) && !(data[key] is bool)) throw new FormatException(key + " must be true or false");
        }

        private static bool HasControl(string value) { foreach (char c in value) if (c < 32 || c == 127) return true; return false; }
        private static bool ValidRoom(string value)
        {
            if (string.IsNullOrEmpty(value) || value.Length > 32) return false;
            foreach (char c in value) if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) return false;
            return true;
        }
        private static bool GetBool(IDictionary<string, object> data, string key, bool fallback)
        { object value; return data.TryGetValue(key, out value) && value is bool ? (bool)value : fallback; }

        public static string DefaultJson()
        {
            return "{\n  \"host\": \"127.0.0.1\",\n  \"port\": 7777,\n  \"room\": \"lobby\",\n  \"name\": \"Player\",\n  \"token\": \"\",\n  \"auto_connect\": true,\n  \"send_hz\": 10,\n  \"reconnect_seconds\": 5,\n  \"show_markers\": true,\n  \"scene_isolation\": true,\n  \"show_hud\": true,\n  \"desktop_mode\": false,\n  \"community_only\": true,\n  \"diagnostics\": true\n}\n";
        }
    }
}
