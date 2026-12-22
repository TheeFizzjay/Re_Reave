using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace ReaveCommunity.Client
{
    // The wire format deliberately uses only the .NET Standard 2.0 API surface.
    public static class Json
    {
        public static Dictionary<string, object> ParseObject(string text)
        {
            object value = new Parser(text).Parse();
            if (!(value is Dictionary<string, object>))
                throw new FormatException("Expected a JSON object.");
            return (Dictionary<string, object>)value;
        }

        public static string Stringify(object value)
        {
            var result = new StringBuilder(256);
            Write(value, result, 0);
            return result.ToString();
        }

        private static void Write(object value, StringBuilder result, int depth)
        {
            if (depth > 16) throw new FormatException("JSON nesting is too deep.");
            if (value == null) { result.Append("null"); return; }
            if (value is string) { WriteString((string)value, result); return; }
            if (value is bool) { result.Append((bool)value ? "true" : "false"); return; }
            if (value is int || value is long || value is short || value is byte)
            { result.Append(Convert.ToString(value, CultureInfo.InvariantCulture)); return; }
            if (value is float || value is double || value is decimal)
            {
                double number = Convert.ToDouble(value, CultureInfo.InvariantCulture);
                if (double.IsNaN(number) || double.IsInfinity(number)) throw new FormatException("Non-finite JSON number.");
                result.Append(number.ToString("R", CultureInfo.InvariantCulture)); return;
            }
            var dictionary = value as IDictionary;
            if (dictionary != null)
            {
                result.Append('{'); bool first = true;
                foreach (DictionaryEntry entry in dictionary)
                {
                    if (!(entry.Key is string)) throw new FormatException("JSON keys must be strings.");
                    if (!first) result.Append(','); first = false;
                    WriteString((string)entry.Key, result); result.Append(':'); Write(entry.Value, result, depth + 1);
                }
                result.Append('}'); return;
            }
            var items = value as IEnumerable;
            if (items != null)
            {
                result.Append('['); bool first = true;
                foreach (object item in items)
                { if (!first) result.Append(','); first = false; Write(item, result, depth + 1); }
                result.Append(']'); return;
            }
            throw new FormatException("Unsupported JSON value: " + value.GetType().FullName);
        }

        private static void WriteString(string value, StringBuilder result)
        {
            result.Append('"');
            foreach (char c in value)
            {
                switch (c)
                {
                    case '"': result.Append("\\\""); break;
                    case '\\': result.Append("\\\\"); break;
                    case '\b': result.Append("\\b"); break;
                    case '\f': result.Append("\\f"); break;
                    case '\n': result.Append("\\n"); break;
                    case '\r': result.Append("\\r"); break;
                    case '\t': result.Append("\\t"); break;
                    default:
                        if (c < 0x20 || char.IsSurrogate(c)) result.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                        else result.Append(c);
                        break;
                }
            }
            result.Append('"');
        }

        private sealed class Parser
        {
            private readonly string text;
            private int index;
            public Parser(string text) { this.text = text ?? throw new FormatException("Empty JSON."); }

            public object Parse()
            {
                if (text.Length > 4096) throw new FormatException("JSON is too large.");
                object value = Read(0); Space();
                if (index != text.Length) throw Error();
                return value;
            }

            private object Read(int depth)
            {
                if (depth > 16) throw new FormatException("JSON nesting is too deep.");
                Space(); if (index >= text.Length) throw Error();
                char c = text[index];
                if (c == '"') return String();
                if (c == '{') return Object(depth + 1);
                if (c == '[') return Array(depth + 1);
                if (c == 't' && Take("true")) return true;
                if (c == 'f' && Take("false")) return false;
                if (c == 'n' && Take("null")) return null;
                if (c == '-' || (c >= '0' && c <= '9')) return Number();
                throw Error();
            }

            private Dictionary<string, object> Object(int depth)
            {
                index++; Space(); var result = new Dictionary<string, object>(StringComparer.Ordinal);
                if (Consume('}')) return result;
                while (true)
                {
                    Space(); if (index >= text.Length || text[index] != '"') throw Error();
                    string key = String(); Space(); if (!Consume(':')) throw Error();
                    if (result.ContainsKey(key)) throw new FormatException("Duplicate JSON key.");
                    result.Add(key, Read(depth)); Space();
                    if (Consume('}')) return result;
                    if (!Consume(',')) throw Error();
                }
            }

            private List<object> Array(int depth)
            {
                index++; Space(); var result = new List<object>();
                if (Consume(']')) return result;
                while (true)
                {
                    result.Add(Read(depth)); Space();
                    if (Consume(']')) return result;
                    if (!Consume(',')) throw Error();
                }
            }

            private string String()
            {
                index++; var result = new StringBuilder();
                while (index < text.Length)
                {
                    char c = text[index++];
                    if (c == '"') return result.ToString();
                    if (c < 0x20) throw Error();
                    if (c != '\\') { result.Append(c); continue; }
                    if (index >= text.Length) throw Error();
                    c = text[index++];
                    switch (c)
                    {
                        case '"': case '\\': case '/': result.Append(c); break;
                        case 'b': result.Append('\b'); break;
                        case 'f': result.Append('\f'); break;
                        case 'n': result.Append('\n'); break;
                        case 'r': result.Append('\r'); break;
                        case 't': result.Append('\t'); break;
                        case 'u':
                            if (index + 4 > text.Length) throw Error();
                            int code = 0;
                            for (int i = 0; i < 4; i++)
                            {
                                int digit = Hex(text[index++]); if (digit < 0) throw Error(); code = code * 16 + digit;
                            }
                            result.Append((char)code); break;
                        default: throw Error();
                    }
                }
                throw Error();
            }

            private double Number()
            {
                int start = index;
                if (text[index] == '-') index++;
                if (index >= text.Length) throw Error();
                if (text[index] == '0') index++;
                else
                {
                    if (text[index] < '1' || text[index] > '9') throw Error();
                    while (index < text.Length && text[index] >= '0' && text[index] <= '9') index++;
                }
                if (index < text.Length && text[index] == '.')
                {
                    index++; int digits = index;
                    while (index < text.Length && text[index] >= '0' && text[index] <= '9') index++;
                    if (digits == index) throw Error();
                }
                if (index < text.Length && (text[index] == 'e' || text[index] == 'E'))
                {
                    index++; if (index < text.Length && (text[index] == '+' || text[index] == '-')) index++;
                    int digits = index;
                    while (index < text.Length && text[index] >= '0' && text[index] <= '9') index++;
                    if (digits == index) throw Error();
                }
                double result;
                if (!double.TryParse(text.Substring(start, index - start), NumberStyles.Float, CultureInfo.InvariantCulture, out result) || double.IsNaN(result) || double.IsInfinity(result)) throw Error();
                return result;
            }

            private void Space() { while (index < text.Length && (text[index] == ' ' || text[index] == '\t' || text[index] == '\n' || text[index] == '\r')) index++; }
            private bool Consume(char c) { if (index < text.Length && text[index] == c) { index++; return true; } return false; }
            private bool Take(string value) { if (index + value.Length <= text.Length && string.CompareOrdinal(text, index, value, 0, value.Length) == 0) { index += value.Length; return true; } return false; }
            private static int Hex(char c) { if (c >= '0' && c <= '9') return c - '0'; if (c >= 'a' && c <= 'f') return c - 'a' + 10; if (c >= 'A' && c <= 'F') return c - 'A' + 10; return -1; }
            private FormatException Error() { return new FormatException("Invalid JSON at character " + index + "."); }
        }
    }
}
