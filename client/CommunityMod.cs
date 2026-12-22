using System;
using MelonLoader;

namespace ReaveCommunity.Client
{
    public sealed class CommunityMod : MelonMod
    {
        private Settings settings;
        private CommunityClient client;
        private UnityBridge bridge;
        private DateTime lastSample = DateTime.MinValue;
        private bool hudWarning, closed;

        public override void OnInitializeMelon()
        {
            string path = Settings.ConfigPath();
            settings = Settings.Load(path, Warning);
            bridge = new UnityBridge(Warning);
            client = new CommunityClient(settings, Info, Warning);
            Info("Reave Community Client v" + Protocol.ClientVersion + "; config: " + path);
            string product = bridge.ProductName();
            if (product.Length > 0 && product.IndexOf("reave", StringComparison.OrdinalIgnoreCase) < 0)
                Warning("Unity product name is '" + product + "'; continuing, but install this mod only in Reave.");
            if (settings.AutoConnect) client.Start(); else Info("Automatic connection is disabled; edit the config and restart to enable it.");
        }

        public override void OnUpdate()
        {
            if (client == null || bridge == null || closed) return;
            if (client.Connected && (DateTime.UtcNow - lastSample).TotalMilliseconds >= 1000.0 / settings.SendHz)
            {
                Pose pose; if (bridge.TryPose(out pose)) client.UpdatePose(pose);
                lastSample = DateTime.UtcNow;
            }
            if (settings.ShowMarkers) bridge.UpdateMarkers(client.Snapshot(), bridge.Scene(), settings.SceneIsolation);
        }

        public override void OnGUI()
        {
            if (client == null || bridge == null || !settings.ShowHud || closed) return;
            string text = "Reave Community | " + client.State + " | room " + settings.Room + " | " + client.PeerCount + " peer(s)\n" + settings.Host + ":" + settings.Port + " | markers " + (settings.ShowMarkers ? "on" : "off");
            string error = client.LastError; if (error.Length > 0) text += "\n" + (error.Length > 70 ? error.Substring(0, 67) + "..." : error);
            if (!bridge.DrawHud(text) && !hudWarning) { hudWarning = true; Info("Unity IMGUI is unavailable; connection status is also written to the MelonLoader log."); }
        }

        public override void OnSceneWasLoaded(int buildIndex, string sceneName) { if (bridge != null) bridge.Clear(); }
        public override void OnSceneWasUnloaded(int buildIndex, string sceneName) { if (bridge != null) bridge.Clear(); }
        public override void OnApplicationQuit() { Shutdown(); }
        public override void OnDeinitializeMelon() { Shutdown(); }

        private void Shutdown()
        {
            if (closed) return; closed = true;
            if (client != null) client.Stop(); if (bridge != null) bridge.Clear();
        }
        private static void Info(string text) { MelonLogger.Msg("[Reave Community] " + text); }
        private static void Warning(string text) { MelonLogger.Warning("[Reave Community] " + text); }
    }
}
