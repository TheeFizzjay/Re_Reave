using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;

namespace ReaveCommunity.Client
{
    internal sealed class UnityBridge
    {
        private readonly Action<string> warning;
        private readonly Dictionary<int, Marker> markers = new Dictionary<int, Marker>();
        private Type cameraType, gameObjectType, transformType, vectorType, quaternionType, sceneManagerType, objectType, primitiveType, rendererType, materialType, colorType, colliderType, guiType, rectType;
        private PropertyInfo cameraMain, cameraAll, cameraTransform, cameraEnabled, gameObjectActive, transformPosition, transformRotation, transformScale, gameObjectLayer, sceneName, rendererMaterial, materialColor, colliderEnabled, applicationProduct;
        private readonly Dictionary<bool, Marker> handMarkers = new Dictionary<bool, Marker>();
        private MethodInfo activeScene, createPrimitive, setActive, destroy, getComponent, guiLabel, guiBox, cameraMainMethod, cameraAllMethod;
        private ConstructorInfo vectorConstructor, quaternionConstructor, colorConstructor, rectConstructor;
        private DateTime nextTry = DateTime.MinValue;
        private bool initialized, hudChecked, hudAvailable, markerWarning;
        private string lastScene = "";

        public UnityBridge(Action<string> warning) { this.warning = warning ?? delegate { }; }

        public string ProductName()
        { Ensure(); if (applicationProduct == null) return ""; try { return applicationProduct.GetValue(null, null) as string ?? ""; } catch (Exception) { return ""; } }

        public string Scene()
        {
            Ensure(); if (activeScene == null || sceneName == null) return "";
            try { object scene = activeScene.Invoke(null, null); return sceneName.GetValue(scene, null) as string ?? ""; } catch (Exception) { return ""; }
        }

        public bool TryPose(out Pose pose)
        {
            pose = new Pose { Qw = 1 }; Ensure(); if (cameraType == null || cameraTransform == null || transformPosition == null) return false;
            try
            {
                object transform = CameraTransform(); if (transform == null) return false;
                object position = transformPosition.GetValue(transform, null); if (position == null) return false;
                pose.X = Number(position, "x"); pose.Y = Number(position, "y"); pose.Z = Number(position, "z");
                if (transformRotation != null)
                {
                    object rotation = transformRotation.GetValue(transform, null);
                    if (rotation != null) { pose.Qx = Number(rotation, "x"); pose.Qy = Number(rotation, "y"); pose.Qz = Number(rotation, "z"); pose.Qw = Number(rotation, "w"); }
                }
                pose.Scene = Scene(); return pose.IsValid();
            }
            catch (Exception) { return false; }
        }

        internal object CameraTransform()
        {
            if (cameraType == null || cameraTransform == null) return null;
            object camera = null;
            if (cameraMain != null) camera = cameraMain.GetValue(null, null);
            else if (cameraMainMethod != null) camera = cameraMainMethod.Invoke(null, null);
            if (camera == null && (cameraAll != null || cameraAllMethod != null))
            {
                object cameras = cameraAll != null ? cameraAll.GetValue(null, null) : cameraAllMethod.Invoke(null, null);
                if (cameras is IEnumerable)
                { foreach (object candidate in (IEnumerable)cameras) if (IsCameraActive(candidate)) { camera = candidate; break; } }
                else if (cameras != null)
                {
                    PropertyInfo length = cameras.GetType().GetProperty("Length", BindingFlags.Public | BindingFlags.Instance);
                    PropertyInfo item = cameras.GetType().GetProperty("Item", BindingFlags.Public | BindingFlags.Instance);
                    if (length != null && item != null)
                    {
                        int count = Convert.ToInt32(length.GetValue(cameras, null));
                        for (int i = 0; i < count; i++) { object candidate = item.GetValue(cameras, new object[] { i }); if (IsCameraActive(candidate)) { camera = candidate; break; } }
                    }
                }
            }
            return camera == null ? null : cameraTransform.GetValue(camera, null);
        }

        public bool ApplyCamera(Pose pose)
        {
            Ensure(); if (transformPosition == null || transformRotation == null || !transformPosition.CanWrite || !transformRotation.CanWrite) return false;
            try
            {
                object transform = CameraTransform(); if (transform == null) return false;
                transformPosition.SetValue(transform, NewVector(pose.X, pose.Y, pose.Z), null);
                transformRotation.SetValue(transform, NewQuaternion(pose.Qx, pose.Qy, pose.Qz, pose.Qw), null);
                return true;
            }
            catch (Exception) { return false; }
        }

        public void UpdateMarkers(Peer[] peers, string scene, bool isolate)
        {
            if (scene != lastScene) { Clear(); lastScene = scene; }
            Ensure();
            if (gameObjectType == null || createPrimitive == null || transformPosition == null)
            {
                if (initialized && !markerWarning) { markerWarning = true; warning("Unity peer markers are unavailable in this build (GameObject.CreatePrimitive/Transform API missing); networking still works."); }
                return;
            }
            var seen = new HashSet<int>();
            foreach (Peer peer in peers)
            {
                if (peer == null) continue;
                if (!peer.HasPose) { Marker waiting; if (markers.TryGetValue(peer.Id, out waiting)) SetActive(waiting.Object, false); continue; }
                bool visible = !isolate || string.Equals(scene, peer.Scene, StringComparison.Ordinal);
                if (!visible) { Marker hidden; if (markers.TryGetValue(peer.Id, out hidden)) SetActive(hidden.Object, false); continue; }
                seen.Add(peer.Id);
                Marker marker; if (!markers.TryGetValue(peer.Id, out marker)) { marker = Create(peer); if (marker == null) continue; markers.Add(peer.Id, marker); }
                SetActive(marker.Object, true);
                DateTime now = DateTime.UtcNow; double dt = marker.Last == DateTime.MinValue ? 1 : Math.Min(0.1, (now - marker.Last).TotalSeconds); marker.Last = now;
                double factor = 1 - Math.Exp(-Math.Max(0, dt) * 14);
                double distance = Math.Sqrt((marker.X-peer.X)*(marker.X-peer.X) + (marker.Y-peer.Y)*(marker.Y-peer.Y) + (marker.Z-peer.Z)*(marker.Z-peer.Z));
                if (!marker.Initialized || distance > 10) factor = 1;
                marker.X += (peer.X-marker.X)*factor; marker.Y += (peer.Y-marker.Y)*factor; marker.Z += (peer.Z-marker.Z)*factor; marker.Initialized = true;
                SetPosition(marker.Transform, marker.X, marker.Y, marker.Z); SetRotation(marker.Transform, peer.Qx, peer.Qy, peer.Qz, peer.Qw);
            }
            var remove = new List<int>(); foreach (KeyValuePair<int, Marker> item in markers) if (!seen.Contains(item.Key)) { if (!HasPeer(peers, item.Key)) remove.Add(item.Key); }
            foreach (int id in remove) { Destroy(markers[id].Object); markers.Remove(id); }
        }

        public void Clear()
        {
            foreach (Marker marker in markers.Values) Destroy(marker.Object); markers.Clear();
            foreach (Marker marker in handMarkers.Values) Destroy(marker.Object); handMarkers.Clear();
        }

        public void UpdateHands(Pose left, Pose right)
        {
            Ensure(); if (gameObjectType == null || createPrimitive == null || transformPosition == null) return;
            UpdateHand(true, left); UpdateHand(false, right);
        }

        private void UpdateHand(bool left, Pose pose)
        {
            Marker marker; if (!handMarkers.TryGetValue(left, out marker))
            {
                marker = Create(new Peer { Id = left ? 1 : 2, Name = left ? "Desktop left hand" : "Desktop right hand" });
                if (marker == null) return;
                handMarkers.Add(left, marker);
                if (transformScale != null && transformScale.CanWrite) try { transformScale.SetValue(marker.Transform, NewVector(0.08, 0.08, 0.08), null); } catch (Exception) { }
            }
            SetPosition(marker.Transform, pose.X, pose.Y, pose.Z); SetRotation(marker.Transform, pose.Qx, pose.Qy, pose.Qz, pose.Qw);
        }

        public bool DisableTelemetry()
        {
            bool changed = false;
            try
            {
                Type analytics = Find("UnityEngine.Analytics.Analytics", "UnityEngine.UnityAnalyticsModule", "UnityEngine.Analytics", "UnityEngine");
                if (analytics != null)
                {
                    changed |= SetStaticBool(analytics, "enabled", false);
                    changed |= SetStaticBool(analytics, "deviceStatsEnabled", false);
                    changed |= SetStaticBool(analytics, "limitUserTracking", true);
                }
            }
            catch (Exception) { }
            try
            {
                Type crash = Find("UnityEngine.CrashReportHandler.CrashReportHandler", "UnityEngine.CrashReportingModule", "UnityEngine.CrashReportHandler", "UnityEngine");
                if (crash != null) changed |= SetStaticBool(crash, "enableCaptureExceptions", false);
            }
            catch (Exception) { }
            return changed;
        }

        private static bool SetStaticBool(Type type, string name, bool value)
        {
            try
            {
                PropertyInfo property = type.GetProperty(name, BindingFlags.Public | BindingFlags.Static);
                if (property != null && property.CanWrite && property.PropertyType == typeof(bool)) { property.SetValue(null, value, null); return true; }
                FieldInfo field = type.GetField(name, BindingFlags.Public | BindingFlags.Static);
                if (field != null && !field.IsInitOnly && field.FieldType == typeof(bool)) { field.SetValue(null, value); return true; }
            }
            catch (Exception) { }
            return false;
        }

        public bool DisableXR()
        {
            bool changed = false;
            try
            {
                Type settings = Find("UnityEngine.XR.XRSettings", "UnityEngine.XRModule", "UnityEngine.VRModule", "UnityEngine.CoreModule", "UnityEngine");
                if (settings != null)
                {
                    PropertyInfo enabled = settings.GetProperty("enabled", BindingFlags.Public | BindingFlags.Static);
                    if (enabled != null && enabled.CanWrite) { enabled.SetValue(null, false, null); changed = true; }
                    PropertyInfo mirror = settings.GetProperty("showDeviceView", BindingFlags.Public | BindingFlags.Static);
                    if (mirror != null && mirror.CanWrite) mirror.SetValue(null, false, null);
                }
            }
            catch (Exception) { }
            try
            {
                Type general = Find("UnityEngine.XR.Management.XRGeneralSettings", "Unity.XR.Management");
                if (general == null) return changed;
                PropertyInfo instance = general.GetProperty("Instance", BindingFlags.Public | BindingFlags.Static);
                if (instance == null) return changed;
                object value = instance.GetValue(null, null); if (value == null) return changed;
                FieldInfo init = general.GetField("m_InitManagerOnStart", BindingFlags.NonPublic | BindingFlags.Instance);
                if (init != null && init.FieldType == typeof(bool)) { init.SetValue(value, false); changed = true; }
                PropertyInfo manager = general.GetProperty("Manager", BindingFlags.Public | BindingFlags.Instance);
                if (manager == null) return changed;
                object target = manager.GetValue(value, null); if (target == null) return changed;
                PropertyInfo loading = target.GetType().GetProperty("automaticLoading", BindingFlags.Public | BindingFlags.Instance);
                if (loading != null && loading.CanWrite) { loading.SetValue(target, false, null); changed = true; }
                PropertyInfo running = target.GetType().GetProperty("automaticRunning", BindingFlags.Public | BindingFlags.Instance);
                if (running != null && running.CanWrite) { running.SetValue(target, false, null); changed = true; }
                PropertyInfo active = target.GetType().GetProperty("activeLoader", BindingFlags.Public | BindingFlags.Instance);
                if (active != null && active.GetValue(target, null) == null) return changed;
                MethodInfo stop = target.GetType().GetMethod("StopSubsystems", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                if (stop != null) { stop.Invoke(target, null); changed = true; }
                MethodInfo deinitialize = target.GetType().GetMethod("DeinitializeLoader", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                if (deinitialize != null) { deinitialize.Invoke(target, null); changed = true; }
            }
            catch (Exception) { }
            return changed;
        }

        public bool DrawHud(string text, bool desktop = false)
        {
            EnsureHud(); if (!hudAvailable) return false;
            try
            {
                object box = NewRect(12, 12, 400, desktop ? 150 : 82); object label = NewRect(20, 20, 384, desktop ? 134 : 66);
                if (box == null || label == null) return false;
                if (guiBox != null) guiBox.Invoke(null, new object[] { box, "" });
                guiLabel.Invoke(null, new object[] { label, text }); return true;
            }
            catch (Exception) { hudAvailable = false; return false; }
        }

        private bool IsCameraActive(object camera)
        {
            if (camera == null) return false;
            try
            {
                if (cameraEnabled != null && !(bool)cameraEnabled.GetValue(camera, null)) return false;
                if (gameObjectActive != null)
                {
                    PropertyInfo gameObject = cameraType.GetProperty("gameObject", BindingFlags.Public | BindingFlags.Instance);
                    if (gameObject != null) { object value = gameObject.GetValue(camera, null); if (value != null && !(bool)gameObjectActive.GetValue(value, null)) return false; }
                }
                return true;
            }
            catch (Exception) { return false; }
        }

        private Marker Create(Peer peer)
        {
            try
            {
                object primitive = Enum.Parse(primitiveType, "Sphere");
                object gameObject = createPrimitive.Invoke(null, new object[] { primitive }); if (gameObject == null) return null;
                PropertyInfo name = gameObjectType.GetProperty("name", BindingFlags.Public | BindingFlags.Instance);
                if (name != null && name.CanWrite) name.SetValue(gameObject, "ReaveCommunity: " + peer.Name + " (#" + peer.Id + ")", null);
                if (gameObjectLayer != null && gameObjectLayer.CanWrite) gameObjectLayer.SetValue(gameObject, 2, null);
                PropertyInfo transform = gameObjectType.GetProperty("transform", BindingFlags.Public | BindingFlags.Instance);
                if (transform == null) { Destroy(gameObject); return null; }
                object value = transform.GetValue(gameObject, null); if (value == null) { Destroy(gameObject); return null; }
                if (transformScale != null && transformScale.CanWrite) transformScale.SetValue(value, NewVector(0.25, 0.25, 0.25), null);
                DisableCollider(gameObject); Color(gameObject, peer.Id);
                return new Marker { Object = gameObject, Transform = value };
            }
            catch (Exception error) { warning("Could not create a peer marker: " + error.Message); return null; }
        }

        private void DisableCollider(object gameObject)
        {
            if (colliderType == null || colliderEnabled == null) return;
            try { object collider = Component(gameObject, colliderType); if (collider != null && colliderEnabled.CanWrite) colliderEnabled.SetValue(collider, false, null); } catch (Exception) { }
        }

        private void Color(object gameObject, int id)
        {
            if (rendererType == null || rendererMaterial == null || materialColor == null || colorConstructor == null) return;
            try
            {
                object renderer = Component(gameObject, rendererType); if (renderer == null) return;
                object material = rendererMaterial.GetValue(renderer, null); if (material == null) return;
                float[][] palette = { new[] { 0.15f, 0.8f, 1f }, new[] { 1f, 0.35f, 0.3f }, new[] { 0.3f, 1f, 0.55f }, new[] { 1f, 0.75f, 0.2f }, new[] { 0.8f, 0.4f, 1f } };
                float[] rgb = palette[(Math.Abs(id) - 1) % palette.Length]; object color = colorConstructor.Invoke(new object[] { rgb[0], rgb[1], rgb[2], 1f });
                if (materialColor.CanWrite) materialColor.SetValue(material, color, null);
            }
            catch (Exception) { }
        }

        private object Component(object gameObject, Type type)
        {
            if (getComponent != null) try { return getComponent.MakeGenericMethod(type).Invoke(gameObject, null); } catch (Exception) { }
            MethodInfo method = gameObjectType.GetMethod("GetComponent", BindingFlags.Public | BindingFlags.Instance, null, new[] { typeof(Type) }, null);
            return method == null ? null : method.Invoke(gameObject, new object[] { type });
        }

        private void SetActive(object gameObject, bool active)
        { if (setActive != null) try { setActive.Invoke(gameObject, new object[] { active }); } catch (Exception) { } }

        private void Destroy(object gameObject)
        { if (destroy != null && gameObject != null) try { destroy.Invoke(null, new object[] { gameObject }); } catch (Exception) { } }

        private void SetPosition(object transform, double x, double y, double z)
        { if (transformPosition != null && transformPosition.CanWrite) try { transformPosition.SetValue(transform, NewVector(x, y, z), null); } catch (Exception) { } }

        private void SetRotation(object transform, double x, double y, double z, double w)
        { if (transformRotation != null && transformRotation.CanWrite) try { transformRotation.SetValue(transform, NewQuaternion(x, y, z, w), null); } catch (Exception) { } }

        private object NewVector(double x, double y, double z)
        { if (vectorConstructor != null) return vectorConstructor.Invoke(new object[] { (float)x, (float)y, (float)z }); object value = Activator.CreateInstance(vectorType); SetNumber(value, "x", x); SetNumber(value, "y", y); SetNumber(value, "z", z); return value; }
        private object NewQuaternion(double x, double y, double z, double w)
        { if (quaternionConstructor != null) return quaternionConstructor.Invoke(new object[] { (float)x, (float)y, (float)z, (float)w }); object value = Activator.CreateInstance(quaternionType); SetNumber(value, "x", x); SetNumber(value, "y", y); SetNumber(value, "z", z); SetNumber(value, "w", w); return value; }
        private object NewRect(float x, float y, float width, float height)
        { return rectConstructor == null ? null : rectConstructor.Invoke(new object[] { x, y, width, height }); }

        private static double Number(object value, string name)
        {
            Type type = value.GetType(); FieldInfo field = type.GetField(name, BindingFlags.Public | BindingFlags.Instance);
            if (field != null) return Convert.ToDouble(field.GetValue(value));
            PropertyInfo property = type.GetProperty(name, BindingFlags.Public | BindingFlags.Instance);
            if (property != null) return Convert.ToDouble(property.GetValue(value, null));
            return 0;
        }
        private static void SetNumber(object value, string name, double number)
        {
            Type type = value.GetType(); FieldInfo field = type.GetField(name, BindingFlags.Public | BindingFlags.Instance);
            if (field != null) field.SetValue(value, (float)number);
            else
            {
                PropertyInfo property = type.GetProperty(name, BindingFlags.Public | BindingFlags.Instance);
                if (property != null && property.CanWrite) property.SetValue(value, (float)number, null);
            }
        }
        private static bool HasPeer(Peer[] peers, int id) { foreach (Peer peer in peers) if (peer != null && peer.Id == id) return true; return false; }

        internal void Ensure()
        {
            if (initialized || DateTime.UtcNow < nextTry) return; nextTry = DateTime.UtcNow.AddSeconds(2);
            try
            {
                Type application = Find("UnityEngine.Application", "UnityEngine.CoreModule", "UnityEngine");
                cameraType = Find("UnityEngine.Camera", "UnityEngine.CoreModule", "UnityEngine");
                gameObjectType = Find("UnityEngine.GameObject", "UnityEngine.CoreModule", "UnityEngine");
                transformType = Find("UnityEngine.Transform", "UnityEngine.CoreModule", "UnityEngine");
                vectorType = Find("UnityEngine.Vector3", "UnityEngine.CoreModule", "UnityEngine");
                quaternionType = Find("UnityEngine.Quaternion", "UnityEngine.CoreModule", "UnityEngine");
                sceneManagerType = Find("UnityEngine.SceneManagement.SceneManager", "UnityEngine.CoreModule", "UnityEngine.SceneManagement");
                objectType = Find("UnityEngine.Object", "UnityEngine.CoreModule", "UnityEngine");
                primitiveType = Find("UnityEngine.PrimitiveType", "UnityEngine.CoreModule", "UnityEngine");
                rendererType = Find("UnityEngine.Renderer", "UnityEngine.CoreModule", "UnityEngine");
                materialType = Find("UnityEngine.Material", "UnityEngine.CoreModule", "UnityEngine");
                colorType = Find("UnityEngine.Color", "UnityEngine.CoreModule", "UnityEngine");
                colliderType = Find("UnityEngine.Collider", "UnityEngine.PhysicsModule", "UnityEngine");
                if (application != null) applicationProduct = application.GetProperty("productName", BindingFlags.Public | BindingFlags.Static);
                if (cameraType != null)
                {
                    cameraMain = cameraType.GetProperty("main", BindingFlags.Public | BindingFlags.Static); cameraAll = cameraType.GetProperty("allCameras", BindingFlags.Public | BindingFlags.Static);
                    if (cameraMain == null) cameraMainMethod = cameraType.GetMethod("get_main", BindingFlags.Public | BindingFlags.Static, null, Type.EmptyTypes, null);
                    if (cameraAll == null) cameraAllMethod = cameraType.GetMethod("get_allCameras", BindingFlags.Public | BindingFlags.Static, null, Type.EmptyTypes, null);
                    cameraTransform = cameraType.GetProperty("transform", BindingFlags.Public | BindingFlags.Instance); cameraEnabled = cameraType.GetProperty("enabled", BindingFlags.Public | BindingFlags.Instance);
                }
                if (gameObjectType != null)
                {
                    gameObjectActive = gameObjectType.GetProperty("activeInHierarchy", BindingFlags.Public | BindingFlags.Instance); gameObjectLayer = gameObjectType.GetProperty("layer", BindingFlags.Public | BindingFlags.Instance);
                    setActive = gameObjectType.GetMethod("SetActive", BindingFlags.Public | BindingFlags.Instance, null, new[] { typeof(bool) }, null);
                    if (primitiveType != null) createPrimitive = gameObjectType.GetMethod("CreatePrimitive", BindingFlags.Public | BindingFlags.Static, null, new[] { primitiveType }, null);
                    foreach (MethodInfo method in gameObjectType.GetMethods(BindingFlags.Public | BindingFlags.Instance)) if (method.Name == "GetComponent" && method.IsGenericMethodDefinition && method.GetGenericArguments().Length == 1 && method.GetParameters().Length == 0) { getComponent = method; break; }
                }
                if (transformType != null) { transformPosition = transformType.GetProperty("position", BindingFlags.Public | BindingFlags.Instance); transformRotation = transformType.GetProperty("rotation", BindingFlags.Public | BindingFlags.Instance); transformScale = transformType.GetProperty("localScale", BindingFlags.Public | BindingFlags.Instance); }
                if (sceneManagerType != null)
                {
                    activeScene = sceneManagerType.GetMethod("GetActiveScene", BindingFlags.Public | BindingFlags.Static, null, Type.EmptyTypes, null);
                    if (activeScene != null) sceneName = activeScene.ReturnType.GetProperty("name", BindingFlags.Public | BindingFlags.Instance);
                }
                if (objectType != null) destroy = objectType.GetMethod("Destroy", BindingFlags.Public | BindingFlags.Static, null, new[] { objectType }, null);
                if (vectorType != null) vectorConstructor = vectorType.GetConstructor(new[] { typeof(float), typeof(float), typeof(float) });
                if (quaternionType != null) quaternionConstructor = quaternionType.GetConstructor(new[] { typeof(float), typeof(float), typeof(float), typeof(float) });
                if (colorType != null) colorConstructor = colorType.GetConstructor(new[] { typeof(float), typeof(float), typeof(float), typeof(float) });
                if (rendererType != null) rendererMaterial = rendererType.GetProperty("material", BindingFlags.Public | BindingFlags.Instance);
                if (materialType != null) materialColor = materialType.GetProperty("color", BindingFlags.Public | BindingFlags.Instance);
                if (colliderType != null) colliderEnabled = colliderType.GetProperty("enabled", BindingFlags.Public | BindingFlags.Instance);
                initialized = cameraType != null && gameObjectType != null && transformType != null && vectorType != null;
            }
            catch (Exception error) { warning("Unity reflection unavailable: " + error.Message); }
        }

        private void EnsureHud()
        {
            if (hudChecked) return; hudChecked = true;
            try
            {
                guiType = Find("UnityEngine.GUI", "UnityEngine.IMGUIModule", "UnityEngine"); rectType = Find("UnityEngine.Rect", "UnityEngine.CoreModule", "UnityEngine");
                if (guiType == null || rectType == null) return;
                rectConstructor = rectType.GetConstructor(new[] { typeof(float), typeof(float), typeof(float), typeof(float) });
                guiLabel = guiType.GetMethod("Label", BindingFlags.Public | BindingFlags.Static, null, new[] { rectType, typeof(string) }, null);
                guiBox = guiType.GetMethod("Box", BindingFlags.Public | BindingFlags.Static, null, new[] { rectType, typeof(string) }, null);
                hudAvailable = guiLabel != null && rectConstructor != null;
            }
            catch (Exception) { hudAvailable = false; }
        }

        internal static Type Find(string name, params string[] assemblies)
        {
            foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                try { Type type = assembly.GetType(name, false); if (type != null) return type; } catch (Exception) { }
            }
            foreach (string assemblyName in assemblies)
            {
                try { Assembly assembly = Assembly.Load(assemblyName); Type type = assembly.GetType(name, false); if (type != null) return type; } catch (Exception) { }
            }
            return null;
        }

        private sealed class Marker
        { public object Object; public object Transform; public double X, Y, Z; public DateTime Last; public bool Initialized; }
    }
}
