using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Security.Cryptography;
using System.Text;

namespace ReaveCommunity.Client
{
    public sealed class Peer
    {
        public int Id;
        public string Name = "";
        public string Scene = "";
        public bool HasPose;
        public double X, Y, Z, Qx, Qy, Qz, Qw = 1;
    }

    public struct Pose
    {
        public string Scene;
        public double X, Y, Z, Qx, Qy, Qz, Qw;
        public bool IsValid() { return IsFinite(X) && IsFinite(Y) && IsFinite(Z) && IsFinite(Qx) && IsFinite(Qy) && IsFinite(Qz) && IsFinite(Qw); }
        private static bool IsFinite(double value) { return !double.IsNaN(value) && !double.IsInfinity(value) && Math.Abs(value) < 1000000; }
    }

    public static class Protocol
    {
        public const int Version = 1;
        public const string ClientVersion = "1.4.0";
        public const int MaxFrame = 4096;

        public static Dictionary<string, object> Message(string type)
        { return new Dictionary<string, object>(StringComparer.Ordinal) { { "type", type } }; }

        public static string GetString(IDictionary<string, object> message, string key, string fallback = "")
        { object value; return message.TryGetValue(key, out value) && value is string ? (string)value : fallback; }

        public static int GetInt(IDictionary<string, object> message, string key, int fallback = 0)
        {
            object value; if (!message.TryGetValue(key, out value) || !(value is double)) return fallback;
            double number = (double)value;
            if (double.IsNaN(number) || double.IsInfinity(number) || number < int.MinValue || number > int.MaxValue || number != Math.Truncate(number)) return fallback;
            return (int)number;
        }

        public static double GetDouble(IDictionary<string, object> message, string key, double fallback = 0)
        { object value; if (!message.TryGetValue(key, out value) || !(value is double)) return fallback; double number = (double)value; return double.IsNaN(number) || double.IsInfinity(number) ? fallback : number; }

        public static bool Has(IDictionary<string, object> message, string key) { return message.ContainsKey(key) && message[key] != null; }

        public static Peer ReadPeer(IDictionary<string, object> message)
        {
            int id = GetInt(message, "id"); if (id <= 0) return null;
            var peer = new Peer { Id = id, Name = GetString(message, "name"), Scene = GetString(message, "scene") };
            if (Has(message, "x") && Has(message, "y") && Has(message, "z"))
            {
                peer.HasPose = true; peer.X = GetDouble(message, "x"); peer.Y = GetDouble(message, "y"); peer.Z = GetDouble(message, "z");
                peer.Qx = GetDouble(message, "qx"); peer.Qy = GetDouble(message, "qy"); peer.Qz = GetDouble(message, "qz"); peer.Qw = GetDouble(message, "qw", 1);
            }
            return peer;
        }

        public static IEnumerable<Peer> ReadPeers(object value)
        {
            var result = new List<Peer>(); var items = value as IEnumerable;
            if (items == null || items is string) return result;
            foreach (object item in items)
            {
                var dictionary = item as IDictionary<string, object>;
                if (dictionary == null) continue;
                Peer peer = ReadPeer(dictionary); if (peer != null) result.Add(peer);
            }
            return result;
        }

        public static string Proof(string token, string nonce)
        {
            using (var hmac = new HMACSHA256(Encoding.UTF8.GetBytes(token)))
            {
                byte[] hash = hmac.ComputeHash(Encoding.UTF8.GetBytes("reave-community-v1:" + nonce));
                var result = new StringBuilder(hash.Length * 2);
                foreach (byte b in hash) result.Append(b.ToString("x2", CultureInfo.InvariantCulture));
                return result.ToString();
            }
        }
    }
}
