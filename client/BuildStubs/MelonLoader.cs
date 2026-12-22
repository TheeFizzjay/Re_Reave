// Build-time API stubs only. Never install this assembly in a game.
// The real MelonLoader.dll is supplied by the game installation at runtime.
using System;

namespace MelonLoader
{
    [AttributeUsage(AttributeTargets.Assembly, AllowMultiple = true)]
    public sealed class MelonInfoAttribute : Attribute
    {
        public MelonInfoAttribute(Type type, string name, string version, string author, string downloadLink = null) { }
    }

    [AttributeUsage(AttributeTargets.Assembly, AllowMultiple = true)]
    public sealed class MelonGameAttribute : Attribute
    {
        public MelonGameAttribute(string developer = null, string name = null) { }
    }

    public abstract class MelonMod
    {
        public virtual void OnInitializeMelon() { }
        public virtual void OnUpdate() { }
        public virtual void OnLateUpdate() { }
        public virtual void OnGUI() { }
        public virtual void OnApplicationQuit() { }
        public virtual void OnDeinitializeMelon() { }
        public virtual void OnSceneWasLoaded(int buildIndex, string sceneName) { }
        public virtual void OnSceneWasUnloaded(int buildIndex, string sceneName) { }
    }

    public static class MelonLogger
    {
        public static void Msg(string text) { }
        public static void Warning(string text) { }
        public static void Error(string text) { }
    }
}
