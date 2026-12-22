using System;
using System.Runtime.InteropServices;

namespace ReaveCommunity.Client
{
    public struct DesktopInput
    {
        public bool Focused, W, A, S, D, Q, E, I, J, K, L, Z, X, One, Three, Zero, Shift, Look;
        public double MouseX, MouseY;
    }

    // Pure movement state; the native runtime handles input when launched through the desktop launcher.
    public sealed class DesktopControls
    {
        public const double Degrees = Math.PI / 180.0;
        public double X, Y, Z, Yaw, Pitch;
        public double LeftX, LeftY, LeftZ, RightX, RightY, RightZ;
        public int Mode = 1;
        private bool initialized, one, three, zero, previousFocus;
        private double previousMouseX, previousMouseY;

        public bool Initialized { get { return initialized; } }
        public string ModeName { get { return Mode == 3 ? "hands" : "body"; } }

        public void Initialize(Pose pose)
        {
            X = pose.X; Y = pose.Y; Z = pose.Z;
            double x = pose.Qx, y = pose.Qy, z = pose.Qz, w = pose.Qw;
            double length = Math.Sqrt(x*x + y*y + z*z + w*w);
            if (length > 0.0001) { x /= length; y /= length; z /= length; w /= length; }
            else { x = y = z = 0; w = 1; }
            double forwardX = 2 * (x*z + w*y), forwardY = 2 * (y*z - w*x), forwardZ = 1 - 2 * (x*x + y*y);
            Yaw = Math.Atan2(forwardX, forwardZ);
            Pitch = Math.Atan2(-forwardY, Math.Sqrt(forwardX*forwardX + forwardZ*forwardZ));
            ResetHands(); initialized = true; previousFocus = false;
        }

        public void ResetHands()
        {
            LeftX = -0.2; LeftY = -0.3; LeftZ = 0.4;
            RightX = 0.2; RightY = -0.3; RightZ = 0.4;
        }

        public void Update(DesktopInput input, double seconds)
        {
            if (!initialized) return;
            if (!input.Focused)
            { previousFocus = false; one = three = zero = false; return; }
            if (input.One && !one) Mode = 1;
            if (input.Three && !three) Mode = 3;
            if (input.Zero && !zero) ResetHands();
            one = input.One; three = input.Three; zero = input.Zero;
            double dt = Math.Max(0, Math.Min(0.1, seconds));
            if (Mode == 1 && input.Look && previousFocus)
            {
                Yaw += (input.MouseX - previousMouseX) * 0.15 * Degrees;
                Pitch = Clamp(Pitch + (input.MouseY - previousMouseY) * 0.15 * Degrees, -85 * Degrees, 85 * Degrees);
            }
            previousMouseX = input.MouseX; previousMouseY = input.MouseY; previousFocus = true;
            if (Mode == 1)
            {
                double horizontal = Axis(input.D, input.A), forward = Axis(input.W, input.S);
                double length = Math.Sqrt(horizontal*horizontal + forward*forward); if (length > 1) { horizontal /= length; forward /= length; }
                double speed = (input.Shift ? 6 : 3) * dt;
                X += (Math.Sin(Yaw)*forward + Math.Cos(Yaw)*horizontal) * speed;
                Z += (Math.Cos(Yaw)*forward - Math.Sin(Yaw)*horizontal) * speed;
                Y += Axis(input.E, input.Q) * speed;
            }
            else
            {
                double handSpeed = 0.4 * dt;
                double lx = Axis(input.D, input.A), lz = Axis(input.W, input.S), rx = Axis(input.L, input.J), rz = Axis(input.I, input.K);
                Normalize(ref lx, ref lz); Normalize(ref rx, ref rz);
                LeftX = Clamp(LeftX + lx*handSpeed, -0.8, 0.8); LeftZ = Clamp(LeftZ + lz*handSpeed, 0.05, 1.2); LeftY = Clamp(LeftY + Axis(input.E, input.Q)*handSpeed, -0.8, 0.8);
                RightX = Clamp(RightX + rx*handSpeed, -0.8, 0.8); RightZ = Clamp(RightZ + rz*handSpeed, 0.05, 1.2); RightY = Clamp(RightY + Axis(input.X, input.Z)*handSpeed, -0.8, 0.8);
            }
        }

        public Pose CameraPose(string scene)
        {
            QuaternionValue rotation = Rotation(Yaw, Pitch);
            return new Pose { Scene = scene, X = X, Y = Y, Z = Z, Qx = rotation.X, Qy = rotation.Y, Qz = rotation.Z, Qw = rotation.W };
        }

        public Pose HandPose(bool left, string scene)
        {
            double x = left ? LeftX : RightX, y = left ? LeftY : RightY, z = left ? LeftZ : RightZ;
            QuaternionValue rotation = Rotation(Yaw, Pitch);
            double forward = y*Math.Sin(Pitch) + z*Math.Cos(Pitch);
            return new Pose { Scene = scene, X = X + x*Math.Cos(Yaw) + forward*Math.Sin(Yaw), Y = Y + y*Math.Cos(Pitch) - z*Math.Sin(Pitch), Z = Z + forward*Math.Cos(Yaw) - x*Math.Sin(Yaw), Qx = rotation.X, Qy = rotation.Y, Qz = rotation.Z, Qw = rotation.W };
        }

        public static bool Boolean(string value, bool fallback = false)
        {
            if (string.IsNullOrWhiteSpace(value)) return fallback;
            value = value.Trim();
            if (value == "1" || string.Equals(value, "true", StringComparison.OrdinalIgnoreCase) || string.Equals(value, "yes", StringComparison.OrdinalIgnoreCase)) return true;
            if (value == "0" || string.Equals(value, "false", StringComparison.OrdinalIgnoreCase) || string.Equals(value, "no", StringComparison.OrdinalIgnoreCase)) return false;
            return fallback;
        }

        private static double Axis(bool positive, bool negative) { return (positive ? 1 : 0) - (negative ? 1 : 0); }
        private static double Clamp(double value, double min, double max) { return value < min ? min : value > max ? max : value; }
        private static void Normalize(ref double x, ref double y) { double length = Math.Sqrt(x*x+y*y); if (length > 1) { x /= length; y /= length; } }

        private static QuaternionValue Rotation(double yaw, double pitch)
        {
            double sy = Math.Sin(yaw/2), cy = Math.Cos(yaw/2), sp = Math.Sin(pitch/2), cp = Math.Cos(pitch/2);
            return new QuaternionValue { X = sp*cy, Y = cp*sy, Z = -sp*sy, W = cp*cy };
        }
        private struct QuaternionValue { public double X, Y, Z, W; }
    }

    internal static class DesktopKeyboard
    {
        [StructLayout(LayoutKind.Sequential)] private struct Point { public int X, Y; }
        [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int key);
        [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
        [DllImport("user32.dll")] [return: MarshalAs(UnmanagedType.Bool)] private static extern bool GetCursorPos(out Point point);
        [DllImport("kernel32.dll")] private static extern uint GetCurrentProcessId();

        public static DesktopInput Read()
        {
            var input = new DesktopInput();
            if (Environment.OSVersion.Platform != PlatformID.Win32NT) return input;
            try
            {
                IntPtr foreground = GetForegroundWindow(); uint process;
                if (foreground == IntPtr.Zero || GetWindowThreadProcessId(foreground, out process) == 0 || process != GetCurrentProcessId()) return input;
                input.Focused = true;
                input.W = Down(0x57); input.A = Down(0x41); input.S = Down(0x53); input.D = Down(0x44); input.Q = Down(0x51); input.E = Down(0x45);
                input.I = Down(0x49); input.J = Down(0x4A); input.K = Down(0x4B); input.L = Down(0x4C); input.Z = Down(0x5A); input.X = Down(0x58);
                input.One = Down(0x31); input.Three = Down(0x33); input.Zero = Down(0x30); input.Shift = Down(0x10); input.Look = Down(0x02);
                Point point; if (GetCursorPos(out point)) { input.MouseX = point.X; input.MouseY = point.Y; }
            }
            catch (Exception) { }
            return input;
        }
        private static bool Down(int key) { return (GetAsyncKeyState(key) & 0x8000) != 0; }
    }
}
