using System;
using System.Collections.Generic;
using System.Reflection;

namespace ReaveCommunity.Client
{
    // Reflection-only Unity UI: a fixed world-space panel for VR and IMGUI as a fallback.
    internal sealed class AccountVisuals
    {
        private const float Scale = 0.002f;
        private readonly UnityBridge bridge;
        private readonly Action<string> warning;
        private readonly Dictionary<string, Visual> visuals = new Dictionary<string, Visual>(StringComparer.Ordinal);
        private Type gameObjectType, transformType, vectorType, quaternionType, primitiveType, objectType, rendererType, materialType, shaderType, colorType, textType, fontType, rectType, guiType, inputType, keyType, screenType, inputDevicesType, nodeType, commonType;
        private ConstructorInfo gameConstructor, vectorConstructor, colorConstructor, rectConstructor;
        private MethodInfo createPrimitive, addComponent, setActive, destroy, shaderFind, materialInt, materialHas, inversePoint, inverseDirection, guiBox, guiLabel, guiButton, guiText, guiPassword, guiName, guiFocus, inputKey, inputMouse, getDevice;
        private PropertyInfo gameTransform, gameName, transformPosition, transformRotation, transformLocalPosition, transformLocalScale, transformLocalRotation, transformParent, transformForward, transformRight, transformUp, materialColor, materialQueue, rendererMaterial, textText, textFont, textSize, textCharacter, textAnchor, textAlignment, textColor, fontMaterial, screenWidth, screenHeight;
        private object root, backdrop, font, triggerFeature, primaryFeature, dark, field, button, primary, hover, textLight, textMuted, textError, textAccent;
        private Type textAnchorType, textAlignmentType;
        private bool checkedTypes, worldAvailable, lastVisible = true, triggerDown, lastToggle, warned;
        private DateTime nextTry = DateTime.MinValue, hoverSince, lastClick;
        private string hovered = "", lastHover = "";

        public AccountVisuals(UnityBridge bridge, Action<string> warning) { this.bridge = bridge; this.warning = warning ?? delegate { }; }
        public bool WorldAvailable { get { return worldAvailable && root != null; } }

        public void Update(AccountScreen screen)
        {
            if (screen == null) return;
            Ensure();
            if (ToggleKey()) screen.Toggle();
            if (!worldAvailable) return;
            try
            {
                bridge.Ensure(); object camera = bridge.CameraTransform(); if (camera == null) return;
                if (root == null || lastVisible != screen.Visible) { Clear(); CreateRoot(camera, screen.Visible); lastVisible = screen.Visible; }
                if (root == null) return;
                Reanchor(camera, screen.Visible);
                AccountItem[] items = screen.Items();
                string hit = Hit(camera, items, screen.Visible); screen.Hover = hit;
                if (hit != hovered) { hovered = hit; hoverSince = DateTime.UtcNow; }
                bool trigger = Trigger(); bool pressed = trigger && !triggerDown; triggerDown = trigger;
                if (!string.IsNullOrEmpty(hit) && IsAction(hit))
                {
                    if (pressed || ((DateTime.UtcNow - hoverSince).TotalSeconds >= 1.3 && lastHover != hit))
                    { if ((DateTime.UtcNow - lastClick).TotalMilliseconds > 350) { screen.Click(hit); lastClick = DateTime.UtcNow; lastHover = hit; } }
                }
                if (string.IsNullOrEmpty(hit)) lastHover = "";
                Sync(screen.Items(), screen.Visible);
            }
            catch (Exception error) { if (!warned) { warned = true; warning("VR account panel unavailable: " + error.Message); } Clear(); worldAvailable = false; checkedTypes = false; nextTry = DateTime.UtcNow.AddSeconds(3); }
        }

        public bool DrawIMGUI(AccountScreen screen)
        {
            if (screen == null) return false; Ensure(); if (guiType == null || rectConstructor == null || guiLabel == null || guiBox == null) return false;
            try
            {
                int width = screenWidth == null ? 1280 : Convert.ToInt32(screenWidth.GetValue(null, null));
                int height = screenHeight == null ? 720 : Convert.ToInt32(screenHeight.GetValue(null, null));
                float x = screen.Visible ? Math.Max(12, (width - AccountScreen.Width) / 2f) : (width >= 620 ? 420 : 12);
                float y = screen.Visible ? Math.Max(12, (height - AccountScreen.Height) / 2f) : (width >= 620 ? 12 : 108);
                if (screen.Visible) guiBox.Invoke(null, new object[] { Rect(x, y, AccountScreen.Width, AccountScreen.Height), "" });
                foreach (AccountItem item in screen.Items())
                {
                    object rect = Rect(x + item.X, y + item.Y, item.Width, item.Height);
                    if (item.Kind == "field")
                    {
                        if (guiName != null) guiName.Invoke(null, new object[] { item.Id });
                        string value = item.Id == "username" ? screen.Username : item.Id == "password" ? screen.Password : screen.Confirm;
                        MethodInfo method = item.Id == "username" ? guiText : guiPassword;
                        if (method != null)
                        {
                            object[] args = item.Id == "username" ? new object[] { rect, value } : new object[] { rect, value, '*' };
                            object result = method.Invoke(null, args); if (result is string) screen.SetField(item.Id, (string)result);
                        }
                        else guiLabel.Invoke(null, new object[] { rect, item.Text });
                    }
                    else if (item.Kind == "button" || item.Kind == "primary" || item.Kind == "key")
                    {
                        if (guiButton != null && (bool)guiButton.Invoke(null, new object[] { rect, item.Text })) screen.Click(item.Id);
                        else guiLabel.Invoke(null, new object[] { rect, item.Text });
                    }
                    else guiLabel.Invoke(null, new object[] { rect, item.Text });
                }
                if (guiFocus != null)
                {
                    string focus = guiFocus.Invoke(null, null) as string; if (focus == "username" || focus == "password" || focus == "confirm") screen.Focus = focus;
                }
                return true;
            }
            catch (Exception) { return false; }
        }

        public void Clear()
        {
            if (root != null && destroy != null) try { destroy.Invoke(null, new object[] { root }); } catch (Exception) { }
            root = null; backdrop = null; visuals.Clear(); hovered = ""; lastHover = "";
        }

        private void Ensure()
        {
            if (checkedTypes || DateTime.UtcNow < nextTry) return; nextTry = DateTime.UtcNow.AddSeconds(3); checkedTypes = true;
            try
            {
                gameObjectType = UnityBridge.Find("UnityEngine.GameObject", "UnityEngine.CoreModule", "UnityEngine"); transformType = UnityBridge.Find("UnityEngine.Transform", "UnityEngine.CoreModule", "UnityEngine");
                vectorType = UnityBridge.Find("UnityEngine.Vector3", "UnityEngine.CoreModule", "UnityEngine"); quaternionType = UnityBridge.Find("UnityEngine.Quaternion", "UnityEngine.CoreModule", "UnityEngine");
                primitiveType = UnityBridge.Find("UnityEngine.PrimitiveType", "UnityEngine.CoreModule", "UnityEngine"); objectType = UnityBridge.Find("UnityEngine.Object", "UnityEngine.CoreModule", "UnityEngine");
                rendererType = UnityBridge.Find("UnityEngine.Renderer", "UnityEngine.CoreModule", "UnityEngine"); materialType = UnityBridge.Find("UnityEngine.Material", "UnityEngine.CoreModule", "UnityEngine"); shaderType = UnityBridge.Find("UnityEngine.Shader", "UnityEngine.CoreModule", "UnityEngine"); colorType = UnityBridge.Find("UnityEngine.Color", "UnityEngine.CoreModule", "UnityEngine");
                textType = UnityBridge.Find("UnityEngine.TextMesh", "UnityEngine.TextRenderingModule", "UnityEngine"); fontType = UnityBridge.Find("UnityEngine.Font", "UnityEngine.TextRenderingModule", "UnityEngine"); textAnchorType = UnityBridge.Find("UnityEngine.TextAnchor", "UnityEngine.TextRenderingModule", "UnityEngine"); textAlignmentType = UnityBridge.Find("UnityEngine.TextAlignment", "UnityEngine.TextRenderingModule", "UnityEngine");
                guiType = UnityBridge.Find("UnityEngine.GUI", "UnityEngine.IMGUIModule", "UnityEngine"); rectType = UnityBridge.Find("UnityEngine.Rect", "UnityEngine.CoreModule", "UnityEngine"); screenType = UnityBridge.Find("UnityEngine.Screen", "UnityEngine.CoreModule", "UnityEngine"); inputType = UnityBridge.Find("UnityEngine.Input", "UnityEngine.InputLegacyModule", "UnityEngine"); keyType = UnityBridge.Find("UnityEngine.KeyCode", "UnityEngine.CoreModule", "UnityEngine");
                inputDevicesType = UnityBridge.Find("UnityEngine.XR.InputDevices", "UnityEngine.XRModule", "UnityEngine"); nodeType = UnityBridge.Find("UnityEngine.XR.XRNode", "UnityEngine.XRModule", "UnityEngine"); commonType = UnityBridge.Find("UnityEngine.XR.CommonUsages", "UnityEngine.XRModule", "UnityEngine");
                if (gameObjectType != null) { gameConstructor = gameObjectType.GetConstructor(new[] { typeof(string) }); gameTransform = Property(gameObjectType, "transform"); gameName = Property(gameObjectType, "name"); setActive = Method(gameObjectType, "SetActive", typeof(bool)); if (primitiveType != null) createPrimitive = Method(gameObjectType, "CreatePrimitive", primitiveType); foreach (MethodInfo method in gameObjectType.GetMethods(BindingFlags.Public | BindingFlags.Instance)) if (method.Name == "AddComponent" && method.IsGenericMethodDefinition && method.GetGenericArguments().Length == 1 && method.GetParameters().Length == 0) { addComponent = method; break; } }
                if (transformType != null) { transformPosition = Property(transformType, "position"); transformRotation = Property(transformType, "rotation"); transformLocalPosition = Property(transformType, "localPosition"); transformLocalScale = Property(transformType, "localScale"); transformLocalRotation = Property(transformType, "localRotation"); transformParent = Property(transformType, "parent"); transformForward = Property(transformType, "forward"); transformRight = Property(transformType, "right"); transformUp = Property(transformType, "up"); if (vectorType != null) { inversePoint = Method(transformType, "InverseTransformPoint", vectorType); inverseDirection = Method(transformType, "InverseTransformDirection", vectorType); } }
                if (objectType != null) destroy = Method(objectType, "Destroy", objectType);
                if (vectorType != null) vectorConstructor = vectorType.GetConstructor(new[] { typeof(float), typeof(float), typeof(float) });
                if (colorType != null) colorConstructor = colorType.GetConstructor(new[] { typeof(float), typeof(float), typeof(float), typeof(float) });
                if (rendererType != null) rendererMaterial = Property(rendererType, "material");
                if (materialType != null) { materialColor = Property(materialType, "color"); materialQueue = Property(materialType, "renderQueue"); materialInt = Method(materialType, "SetInt", typeof(string), typeof(int)); materialHas = Method(materialType, "HasProperty", typeof(string)); }
                if (shaderType != null) shaderFind = Method(shaderType, "Find", typeof(string));
                if (textType != null) { textText = Property(textType, "text"); textFont = Property(textType, "font"); textSize = Property(textType, "fontSize"); textCharacter = Property(textType, "characterSize"); textAnchor = Property(textType, "anchor"); textAlignment = Property(textType, "alignment"); textColor = Property(textType, "color"); }
                if (fontType != null) fontMaterial = Property(fontType, "material");
                if (rectType != null) rectConstructor = rectType.GetConstructor(new[] { typeof(float), typeof(float), typeof(float), typeof(float) });
                if (guiType != null && rectType != null) { guiBox = Method(guiType, "Box", rectType, typeof(string)); guiLabel = Method(guiType, "Label", rectType, typeof(string)); guiButton = Method(guiType, "Button", rectType, typeof(string)); guiText = Method(guiType, "TextField", rectType, typeof(string)); guiPassword = Method(guiType, "PasswordField", rectType, typeof(string), typeof(char)); guiName = Method(guiType, "SetNextControlName", typeof(string)); guiFocus = Method(guiType, "GetNameOfFocusedControl"); }
                if (screenType != null) { screenWidth = Property(screenType, "width"); screenHeight = Property(screenType, "height"); }
                if (inputType != null && keyType != null) inputKey = Method(inputType, "GetKeyDown", keyType);
                if (inputType != null) inputMouse = Method(inputType, "GetMouseButtonDown", typeof(int));
                if (inputDevicesType != null && nodeType != null) getDevice = Method(inputDevicesType, "GetDeviceAtXRNode", nodeType);
                if (commonType != null) { triggerFeature = Get(commonType, "triggerButton"); primaryFeature = Get(commonType, "primaryButton"); }
                worldAvailable = gameConstructor != null && gameTransform != null && transformType != null && vectorConstructor != null && colorConstructor != null && createPrimitive != null && textType != null && textText != null && addComponent != null && transformLocalPosition != null && transformLocalScale != null && transformPosition != null && transformRotation != null && transformForward != null && transformRight != null && transformUp != null && inversePoint != null && inverseDirection != null;
                if (!worldAvailable) checkedTypes = false;
            }
            catch (Exception) { worldAvailable = false; checkedTypes = false; }
        }

        private void CreateRoot(object camera, bool visible)
        {
            root = gameConstructor.Invoke(new object[] { "ReaveCommunity: Account" }); if (gameName != null) gameName.SetValue(root, "ReaveCommunity: Account", null);
            object transform = gameTransform.GetValue(root, null); if (transform == null) { Clear(); return; }
            backdrop = Quad(root, "Backdrop", 0, 0, visible ? AccountScreen.Width : 180, visible ? AccountScreen.Height : 56, 0, 4000, Color(0.035f, 0.055f, 0.085f, 0.96f));
            if (backdrop == null) { Clear(); worldAvailable = false; return; }
            dark = Color(0.06f, 0.085f, 0.13f, 1); field = Color(0.10f, 0.15f, 0.22f, 1); button = Color(0.13f, 0.20f, 0.30f, 1); primary = Color(0.10f, 0.45f, 0.58f, 1); hover = Color(0.17f, 0.58f, 0.70f, 1);
            textLight = Color(0.93f, 0.97f, 1, 1); textMuted = Color(0.62f, 0.73f, 0.84f, 1); textError = Color(1, 0.42f, 0.38f, 1); textAccent = Color(0.33f, 0.86f, 0.98f, 1);
            if (font == null && fontType != null)
            {
                MethodInfo dynamic = Method(fontType, "CreateDynamicFontFromOSFont", typeof(string), typeof(int));
                if (dynamic != null) try { font = dynamic.Invoke(null, new object[] { "Arial", 64 }); } catch (Exception) { }
                if (font == null)
                {
                    Type resources = UnityBridge.Find("UnityEngine.Resources", "UnityEngine.CoreModule", "UnityEngine");
                    if (resources != null) foreach (MethodInfo method in resources.GetMethods(BindingFlags.Public | BindingFlags.Static))
                    {
                        if (method.Name != "GetBuiltinResource" || method.GetParameters().Length != 2) continue;
                        object type = fontType; Type parameter = method.GetParameters()[0].ParameterType;
                        if (parameter != typeof(Type)) { Type ilType = UnityBridge.Find("Il2CppSystem.Type", "Il2Cppmscorlib", "Il2CppInterop.Runtime"); MethodInfo convert = ilType == null ? null : Method(ilType, "GetType", typeof(string)); if (convert == null) continue; try { type = convert.Invoke(null, new object[] { fontType.FullName }); } catch (Exception) { continue; } }
                        foreach (string name in new[] { "LegacyRuntime.ttf", "Arial.ttf" }) try { font = method.Invoke(null, new object[] { type, name }); if (font != null) break; } catch (Exception) { }
                        if (font != null) break;
                    }
                }
            }
            Anchor(camera, visible);
        }

        private void Anchor(object camera, bool visible)
        {
            if (root == null || camera == null) return;
            object rootTransform = gameTransform.GetValue(root, null);
            float[] position = Numbers(transformPosition.GetValue(camera, null)); float[] forward = Numbers(transformForward.GetValue(camera, null)); float[] right = Numbers(transformRight.GetValue(camera, null)); float[] up = Numbers(transformUp.GetValue(camera, null));
            float distance = visible ? 2f : 1.8f;
            float x = position[0] + forward[0] * distance, y = position[1] + forward[1] * distance, z = position[2] + forward[2] * distance;
            if (!visible) { x += right[0] * -0.65f + up[0] * -0.45f; y += right[1] * -0.65f + up[1] * -0.45f; z += right[2] * -0.65f + up[2] * -0.45f; }
            transformPosition.SetValue(rootTransform, Vector(x, y, z), null); transformRotation.SetValue(rootTransform, transformRotation.GetValue(camera, null), null);
        }

        private void Reanchor(object camera, bool visible)
        {
            if (root == null || camera == null) return;
            object rootTransform = gameTransform.GetValue(root, null); float[] a = Numbers(transformPosition.GetValue(camera, null)); float[] b = Numbers(transformPosition.GetValue(rootTransform, null)); float[] forward = Numbers(transformForward.GetValue(camera, null));
            float dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2]; float distance = (float)Math.Sqrt(dx*dx + dy*dy + dz*dz);
            if (distance > 4 || (distance > 0.01f && (dx*forward[0] + dy*forward[1] + dz*forward[2]) / distance < 0.25f)) Anchor(camera, visible);
        }

        private void Sync(AccountItem[] items, bool visible)
        {
            var seen = new HashSet<string>(StringComparer.Ordinal);
            foreach (AccountItem item in items)
            {
                seen.Add(item.Id); Visual visual; if (!visuals.TryGetValue(item.Id, out visual)) { visual = Create(item, visible); if (visual == null) { if (item.Id == "title" || item.Id == "open") { Clear(); worldAvailable = false; return; } continue; } visuals[item.Id] = visual; }
                if (visual.Text != null && textText != null && (visual.Value != item.Text || visual.Kind != item.Kind))
                {
                    textText.SetValue(visual.Text, Wrap(item.Text, item.Kind), null);
                    if (visual.Kind != item.Kind && textColor != null) textColor.SetValue(visual.Text, item.Kind == "muted" ? textMuted : item.Kind == "error" ? textError : item.Kind == "title" || item.Kind == "code" ? textAccent : textLight, null);
                    visual.Value = item.Text; visual.Kind = item.Kind;
                }
                bool selected = item.Selected || item.Id == hovered;
                if (visual.Background != null && visual.Selected != selected) { SetMaterialColor(visual.Background, selected ? hover : item.Kind == "primary" ? primary : item.Kind == "field" ? field : button); visual.Selected = selected; }
            }
            var remove = new List<string>(); foreach (KeyValuePair<string, Visual> item in visuals) if (!seen.Contains(item.Key)) remove.Add(item.Key);
            foreach (string id in remove) { Visual visual = visuals[id]; if (visual.Background != null) Destroy(visual.Background); if (visual.Text != null) Destroy(visual.TextObject); visuals.Remove(id); }
        }

        private Visual Create(AccountItem item, bool visible)
        {
            bool background = item.Kind == "button" || item.Kind == "primary" || item.Kind == "key" || item.Kind == "field";
            object quad = background ? Quad(root, item.Id, item.X + item.Width/2f, item.Y + item.Height/2f, item.Width, item.Height, -0.015f, 4001, item.Selected || item.Id == hovered ? hover : item.Kind == "primary" ? primary : item.Kind == "field" ? field : button) : null;
            object textObject = gameConstructor.Invoke(new object[] { "ReaveCommunity: " + item.Id }); object transform = gameTransform.GetValue(textObject, null); transformParent.SetValue(transform, gameTransform.GetValue(root, null), null);
            float x = item.X + (background ? 8 : 0), y = item.Y + item.Height/2f;
            transformLocalPosition.SetValue(transform, Vector((x - (visible ? AccountScreen.Width : 180)/2f) * Scale, ((visible ? AccountScreen.Height : 56)/2f - y) * Scale, -0.045f), null);
            object text = addComponent.MakeGenericMethod(textType).Invoke(textObject, null); if (text == null) { Destroy(textObject); return null; }
            if (textFont != null && font != null) textFont.SetValue(text, font, null);
            if (textSize != null) textSize.SetValue(text, 64, null);
            if (textCharacter != null) textCharacter.SetValue(text, item.Kind == "title" ? 0.065f : item.Kind == "code" ? 0.060f : item.Kind == "key" || item.Kind == "status" || item.Kind == "error" || item.Kind == "muted" || item.Kind == "label" ? 0.032f : 0.042f, null);
            if (textAnchor != null && textAnchorType != null) try { textAnchor.SetValue(text, Enum.Parse(textAnchorType, "MiddleLeft"), null); } catch (Exception) { }
            if (textAlignment != null && textAlignmentType != null) try { textAlignment.SetValue(text, Enum.Parse(textAlignmentType, "Left"), null); } catch (Exception) { }
            object color = item.Kind == "muted" ? textMuted : item.Kind == "error" ? textError : item.Kind == "title" || item.Kind == "code" ? textAccent : textLight;
            if (textColor != null) textColor.SetValue(text, color, null);
            if (textText != null) textText.SetValue(text, Wrap(item.Text, item.Kind), null);
            if (rendererType != null && rendererMaterial != null) try { object renderer = Component(textObject, rendererType); if (renderer != null) { object material = rendererMaterial.GetValue(renderer, null); if (material != null && materialQueue != null) materialQueue.SetValue(material, 4003, null); } } catch (Exception) { }
            return new Visual { Background = quad, TextObject = textObject, Text = text, Value = item.Text, Kind = item.Kind, Selected = item.Selected || item.Id == hovered };
        }

        private object Quad(object parent, string name, float x, float y, float width, float height, float z, int queue, object color)
        {
            object value = createPrimitive.Invoke(null, new object[] { Enum.Parse(primitiveType, "Quad") }); if (value == null) return null;
            if (gameName != null) gameName.SetValue(value, "ReaveCommunity: " + name, null);
            object transform = gameTransform.GetValue(value, null); transformParent.SetValue(transform, gameTransform.GetValue(parent, null), null);
            bool full = name == "Backdrop"; float panelWidth = lastVisible ? AccountScreen.Width : 180, panelHeight = lastVisible ? AccountScreen.Height : 56;
            if (full) { panelWidth = width; panelHeight = height; x = width/2f; y = height/2f; }
            transformLocalPosition.SetValue(transform, Vector((x-panelWidth/2f)*Scale, (panelHeight/2f-y)*Scale, z), null); transformLocalScale.SetValue(transform, Vector(width*Scale, height*Scale, 1), null);
            DisableCollider(value); if (rendererMaterial != null && rendererType != null) try { object renderer = Component(value, rendererType); if (renderer != null) { object material = Material(); if (material != null) rendererMaterial.SetValue(renderer, material, null); if (materialQueue != null && material != null) materialQueue.SetValue(material, queue, null); SetMaterialColor(value, color); } } catch (Exception) { }
            return value;
        }

        private object Material()
        {
            if (materialType == null || shaderType == null || shaderFind == null) return null;
            string[] names = { "UI/Default", "Sprites/Default", "Unlit/Color", "Standard" };
            foreach (string name in names)
            {
                try { object shader = shaderFind.Invoke(null, new object[] { name }); if (shader == null) continue; ConstructorInfo constructor = materialType.GetConstructor(new[] { shaderType }); if (constructor != null) { object material = constructor.Invoke(new object[] { shader }); if (materialInt != null) { foreach (string property in new[] { "_ZWrite", "unity_GUIZTestMode" }) try { if (materialHas == null || (bool)materialHas.Invoke(material, new object[] { property })) materialInt.Invoke(material, new object[] { property, property == "_ZWrite" ? 0 : 8 }); } catch (Exception) { } } return material; } } catch (Exception) { }
            }
            return null;
        }

        private void SetMaterialColor(object gameObject, object color)
        {
            if (gameObject == null || rendererType == null || rendererMaterial == null || materialColor == null || color == null) return;
            try { object renderer = Component(gameObject, rendererType); if (renderer == null) return; object material = rendererMaterial.GetValue(renderer, null); if (material != null) materialColor.SetValue(material, color, null); } catch (Exception) { }
        }

        private void DisableCollider(object gameObject)
        {
            try { Type collider = UnityBridge.Find("UnityEngine.Collider", "UnityEngine.PhysicsModule", "UnityEngine"); if (collider == null) return; object value = Component(gameObject, collider); PropertyInfo enabled = Property(collider, "enabled"); if (value != null && enabled != null && enabled.CanWrite) enabled.SetValue(value, false, null); } catch (Exception) { }
        }

        private object Component(object gameObject, Type type)
        {
            if (gameObject == null || type == null) return null;
            try
            {
                foreach (MethodInfo method in gameObjectType.GetMethods(BindingFlags.Public | BindingFlags.Instance)) if (method.Name == "GetComponent" && method.IsGenericMethodDefinition && method.GetGenericArguments().Length == 1 && method.GetParameters().Length == 0) return method.MakeGenericMethod(type).Invoke(gameObject, null);
            }
            catch (Exception) { }
            try { MethodInfo method = Method(gameObjectType, "GetComponent", typeof(Type)); return method == null ? null : method.Invoke(gameObject, new object[] { type }); } catch (Exception) { return null; }
        }

        private string Hit(object camera, AccountItem[] items, bool visible)
        {
            if (root == null || camera == null) return "";
            object rootTransform = gameTransform.GetValue(root, null); float[] origin = Numbers(inversePoint.Invoke(rootTransform, new object[] { transformPosition.GetValue(camera, null) })); float[] direction = Numbers(inverseDirection.Invoke(rootTransform, new object[] { transformForward.GetValue(camera, null) }));
            if (Math.Abs(direction[2]) < 0.001f) return ""; float t = -origin[2]/direction[2]; if (t < 0 || t > 8) return "";
            float x = (origin[0] + direction[0]*t)/Scale + (visible ? AccountScreen.Width : 180)/2f, y = (visible ? AccountScreen.Height : 56)/2f - (origin[1] + direction[1]*t)/Scale;
            foreach (AccountItem item in items) if (IsAction(item.Id) && x >= item.X && x <= item.X + item.Width && y >= item.Y && y <= item.Y + item.Height) return item.Id;
            return "";
        }

        private bool Trigger()
        {
            if (getDevice != null && nodeType != null)
            {
                foreach (string name in new[] { "RightHand", "LeftHand" })
                {
                    try
                    {
                        object device = getDevice.Invoke(null, new object[] { Enum.Parse(nodeType, name) }); if (device == null) continue;
                        foreach (object feature in new[] { triggerFeature, primaryFeature })
                        {
                            if (feature == null) continue; Type usage = feature.GetType(); MethodInfo method = device.GetType().GetMethod("TryGetFeatureValue", BindingFlags.Public | BindingFlags.Instance, null, new[] { usage, typeof(bool).MakeByRefType() }, null); if (method == null) continue;
                            object[] args = { feature, false }; object result = method.Invoke(device, args); if (result is bool && (bool)result && args[1] is bool && (bool)args[1]) return true;
                        }
                    }
                    catch (Exception) { }
                }
            }
            if (inputMouse != null) try { return (bool)inputMouse.Invoke(null, new object[] { 0 }); } catch (Exception) { }
            return false;
        }

        public bool ToggleKey()
        {
            if (inputKey == null || keyType == null) return false;
            try { bool down = (bool)inputKey.Invoke(null, new object[] { Enum.Parse(keyType, "F8") }); bool pressed = down && !lastToggle; lastToggle = down; return pressed; } catch (Exception) { return false; }
        }

        private static bool IsAction(string id) { return id == "open" || id == "close" || id == "guest" || id == "username" || id == "password" || id == "confirm" || id == "remember" || id == "switch" || id == "login" || id == "register" || id == "discord" || id == "refresh" || id == "logout" || id == "shift" || id == "backspace" || id.StartsWith("key:", StringComparison.Ordinal); }
        private static string Wrap(string text, string kind)
        {
            if (text == null) return ""; int limit = kind == "status" || kind == "error" || kind == "label" ? 70 : 90;
            if (text.Length <= limit) return text;
            int split = text.LastIndexOf(' ', limit); if (split < limit/2) split = limit;
            return text.Substring(0, split) + "\n" + text.Substring(split).TrimStart();
        }
        private object Vector(float x, float y, float z) { return vectorConstructor.Invoke(new object[] { x, y, z }); }
        private object Color(float r, float g, float b, float a) { return colorConstructor.Invoke(new object[] { r, g, b, a }); }
        private object Rect(float x, float y, float width, float height) { return rectConstructor.Invoke(new object[] { x, y, width, height }); }
        private void Destroy(object value) { if (value != null && destroy != null) try { destroy.Invoke(null, new object[] { value }); } catch (Exception) { } }
        private static float[] Numbers(object value) { if (value == null) return new float[3]; Type type = value.GetType(); return new[] { Number(type, value, "x"), Number(type, value, "y"), Number(type, value, "z") }; }
        private static float Number(Type type, object value, string name) { FieldInfo field = type.GetField(name, BindingFlags.Public | BindingFlags.Instance); if (field != null) return Convert.ToSingle(field.GetValue(value)); PropertyInfo property = Property(type, name); return property == null ? 0 : Convert.ToSingle(property.GetValue(value, null)); }
        private static PropertyInfo Property(Type type, string name) { return type == null ? null : type.GetProperty(name, BindingFlags.Public | BindingFlags.Static | BindingFlags.Instance); }
        private static MethodInfo Method(Type type, string name, params Type[] args) { return type == null ? null : type.GetMethod(name, BindingFlags.Public | BindingFlags.Static | BindingFlags.Instance, null, args, null); }
        private static object Get(Type type, string name) { if (type == null) return null; PropertyInfo property = Property(type, name); if (property != null) return property.GetValue(null, null); FieldInfo field = type.GetField(name, BindingFlags.Public | BindingFlags.Static); return field == null ? null : field.GetValue(null); }

        private sealed class Visual { public object Background, TextObject, Text; public string Value, Kind; public bool Selected; }
    }
}
