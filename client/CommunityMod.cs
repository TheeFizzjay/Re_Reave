using System;
using System.Collections.Generic;
using MelonLoader;

namespace ReaveCommunity.Client
{
    public sealed class CommunityMod : MelonMod
    {
        private Settings settings;
        private CommunityClient client;
        private UnityBridge bridge;
        private DesktopControls desktop;
        private GameDiagnostics diagnostics;
        private AccountScreen account;
        private AccountVisuals accountVisuals;
        private readonly List<string> earlyWarnings = new List<string>();
        private DateTime lastSample = DateTime.MinValue, lastDesktop = DateTime.MinValue;
        private bool hudWarning, closed, runtimeMode, cameraWarning, xrDisabled, forwarding;

        public override void OnInitializeMelon()
        {
            string path = Settings.ConfigPath();
            settings = Settings.Load(path, Warning);
            bridge = new UnityBridge(Warning);
            client = new CommunityClient(settings, Info, Warning);
            account = new AccountScreen(client, new AccountStorage(AccountStorage.DefaultPath(), settings.Host, settings.Port, Warning));
            accountVisuals = new AccountVisuals(bridge, Warning);
            forwarding = settings.Diagnostics && !string.Equals(Environment.GetEnvironmentVariable("REAVE_LAUNCHER_LOGS"), "1", StringComparison.Ordinal);
            foreach (string early in earlyWarnings) SendClientDiagnostic("warning", early);
            earlyWarnings.Clear();
            if (settings.CommunityOnly)
            {
                bool telemetry = bridge.DisableTelemetry();
                Info("Community-only: Unity analytics/crash capture " + (telemetry ? "disabled where available" : "APIs unavailable") + ". This is not a native firewall; no administrator or firewall setup is required for VR.");
            }
            if (settings.DesktopMode)
            {
                string runtime = Environment.GetEnvironmentVariable("REAVE_DESKTOP_RUNTIME") ?? "";
                string manifest = Environment.GetEnvironmentVariable("XR_RUNTIME_JSON") ?? "";
                runtimeMode = string.Equals(runtime, "puppetxr", StringComparison.OrdinalIgnoreCase) || manifest.IndexOf("puppetxr", StringComparison.OrdinalIgnoreCase) >= 0;
                if (runtimeMode) Info("Desktop headset: puppetxr (process-local). Click the preview; WASD moves, mouse looks, 3 controls both hands, F1 shows controls.");
                else
                {
                    desktop = new DesktopControls();
                    xrDisabled = bridge.DisableXR();
                    Info("Desktop flat fallback: " + (xrDisabled ? "Unity XR disabled" : "Unity XR API unavailable or already stopped") + ". Hold right mouse to look; WASD moves; 3 controls hands; 1 returns to body.");
                }
            }
            Info("Reave Community Client v" + Protocol.ClientVersion + "; config: " + path);
            if (forwarding)
            {
                diagnostics = new GameDiagnostics(GameDiagnostics.GameDirectory(), client.QueueDiagnostic);
                diagnostics.Start();
                Info("VR game diagnostics enabled: sanitized MelonLoader/Unity logs are queued for the community relay; no Discord token or PC admin changes are needed by players.");
            }
            else Info(settings.Diagnostics ? "Game log forwarding is handled by the optional desktop launcher." : "Game diagnostics disabled; relay joins and online status are independent.");
            string product = bridge.ProductName();
            if (product.Length > 0 && product.IndexOf("reave", StringComparison.OrdinalIgnoreCase) < 0)
                Warning("Unity product name is '" + product + "'; continuing, but install this mod only in Reave.");
            if (settings.AutoConnect) client.Start(); else Info("Automatic connection is disabled; edit the config and restart to enable it.");
        }

        public override void OnUpdate()
        {
            if (client == null || bridge == null || closed) return;
            if (account != null) account.Poll();
            if (accountVisuals != null && account != null)
            { if (settings.DesktopMode) { if (accountVisuals.ToggleKey()) account.Toggle(); } else accountVisuals.Update(account); }
            if (client.Connected && (DateTime.UtcNow - lastSample).TotalMilliseconds >= 1000.0 / settings.SendHz)
            {
                Pose pose; if (bridge.TryPose(out pose)) client.UpdatePose(pose);
                lastSample = DateTime.UtcNow;
            }
            if (settings.ShowMarkers) bridge.UpdateMarkers(client.Snapshot(), bridge.Scene(), settings.SceneIsolation);
        }

        public override void OnLateUpdate()
        {
            if (closed || desktop == null || runtimeMode || bridge == null) return;
            DateTime now = DateTime.UtcNow;
            double seconds = lastDesktop == DateTime.MinValue ? 0 : (now - lastDesktop).TotalSeconds; lastDesktop = now;
            if (!desktop.Initialized)
            {
                Pose current; if (!bridge.TryPose(out current)) return;
                desktop.Initialize(current);
            }
            desktop.Update(DesktopKeyboard.Read(), seconds);
            string scene = bridge.Scene(); Pose camera = desktop.CameraPose(scene);
            if (!bridge.ApplyCamera(camera) && !cameraWarning) { cameraWarning = true; Warning("Desktop fallback could not move the Unity camera; use launch-desktop.bat for native headset emulation."); }
            if (settings.ShowMarkers) bridge.UpdateHands(desktop.HandPose(true, scene), desktop.HandPose(false, scene));
        }

        public override void OnGUI()
        {
            if (client == null || bridge == null || closed) return;
            if (accountVisuals != null && account != null && (settings.DesktopMode || !accountVisuals.WorldAvailable)) accountVisuals.DrawIMGUI(account);
            if (!settings.ShowHud) return;
            string text = "Reave Community | " + client.State + " | room " + settings.Room + " | " + client.PeerCount + " peer(s)\n" + settings.Host + ":" + settings.Port + " | markers " + (settings.ShowMarkers ? "on" : "off");
            if (settings.DesktopMode) text += runtimeMode ? "\nDesktop headset | 1 body | 3 hands | F1 controls" : "\nFlat fallback | 1 body | 3 hands | 0 reset hands\nWASD / IJKL: hands | right mouse: look";
            if (settings.DesktopMode) text += "\nCommunity relay only | original login not replaced";
            if (account != null && account.SignedIn) text += "\nAccount: " + account.Username + (account.DiscordId.Length > 0 ? " | Discord linked" : "");
            string error = client.LastError; if (error.Length > 0) text += "\n" + (error.Length > 70 ? error.Substring(0, 67) + "..." : error);
            if (!bridge.DrawHud(text, settings.DesktopMode) && !hudWarning) { hudWarning = true; Info("Unity IMGUI is unavailable; connection status is also written to the MelonLoader log."); }
        }

        public override void OnSceneWasLoaded(int buildIndex, string sceneName) { if (bridge != null) bridge.Clear(); if (accountVisuals != null) accountVisuals.Clear(); if (desktop != null) desktop = new DesktopControls(); Info("Unity scene loaded: " + sceneName + " (#" + buildIndex + ")."); }
        public override void OnSceneWasUnloaded(int buildIndex, string sceneName) { if (bridge != null) bridge.Clear(); if (accountVisuals != null) accountVisuals.Clear(); if (desktop != null) desktop = new DesktopControls(); Info("Unity scene unloaded: " + sceneName + " (#" + buildIndex + ")."); }
        public override void OnApplicationQuit() { Shutdown(); }
        public override void OnDeinitializeMelon() { Shutdown(); }

        private void Shutdown()
        {
            if (closed) return; closed = true;
            if (diagnostics != null) diagnostics.Stop();
            if (client != null) client.Stop(); if (bridge != null) bridge.Clear(); if (accountVisuals != null) accountVisuals.Clear();
        }
        private void Info(string text) { MelonLogger.Msg("[Reave Community] " + text); SendClientDiagnostic("info", text); }
        private void Warning(string text)
        {
            MelonLogger.Warning("[Reave Community] " + text);
            if (client == null) { if (earlyWarnings.Count < 8) earlyWarnings.Add(text); }
            else SendClientDiagnostic("warning", text);
        }
        private void SendClientDiagnostic(string level, string text)
        {
            if (!forwarding || client == null) return;
            var value = GameDiagnostics.GameEvent("game_log", level, text); value["source"] = "client"; client.QueueDiagnostic(value);
        }
    }
}
