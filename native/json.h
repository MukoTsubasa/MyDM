#pragma once

#include <cctype>
#include <map>
#include <string>
#include <vector>

// Small bounded JSON reader for native messaging. It rejects invalid escapes,
// malformed UTF-16 pairs and excessive nesting rather than guessing at input.
struct Json {
    enum class Type { null, boolean, number, string, object, array } type = Type::null;
    std::string text;
    std::map<std::string, Json> fields;
    std::vector<Json> items;
    const Json* get(const char* key) const {
        auto found = fields.find(key);
        return type == Type::object && found != fields.end() ? &found->second : nullptr;
    }
    std::string string(const char* key) const {
        auto value = get(key);
        return value && value->type == Type::string ? value->text : "";
    }
};

class JsonParser {
    const std::string& input;
    size_t pos = 0;
    void space() {
        while (pos < input.size() && (input[pos] == ' ' || input[pos] == '\t' ||
               input[pos] == '\r' || input[pos] == '\n')) ++pos;
    }
    int hex() {
        if (pos >= input.size()) return -1;
        char ch = input[pos++];
        if (ch >= '0' && ch <= '9') return ch - '0';
        if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
        if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
        return -1;
    }
    int unicode() {
        int code = 0;
        for (int i = 0; i < 4; ++i) {
            int digit = hex();
            if (digit < 0) return -1;
            code = code * 16 + digit;
        }
        return code;
    }
    static void append_utf8(std::string& out, unsigned code) {
        if (code < 0x80) out.push_back(char(code));
        else if (code < 0x800) {
            out.push_back(char(0xC0 | (code >> 6)));
            out.push_back(char(0x80 | (code & 63)));
        } else if (code < 0x10000) {
            out.push_back(char(0xE0 | (code >> 12)));
            out.push_back(char(0x80 | ((code >> 6) & 63)));
            out.push_back(char(0x80 | (code & 63)));
        } else {
            out.push_back(char(0xF0 | (code >> 18)));
            out.push_back(char(0x80 | ((code >> 12) & 63)));
            out.push_back(char(0x80 | ((code >> 6) & 63)));
            out.push_back(char(0x80 | (code & 63)));
        }
    }
    bool parse_string(std::string& out) {
        if (pos >= input.size() || input[pos++] != '"') return false;
        while (pos < input.size()) {
            unsigned char ch = static_cast<unsigned char>(input[pos++]);
            if (ch == '"') return true;
            if (ch < 32) return false;
            if (ch != '\\') { out.push_back(char(ch)); continue; }
            if (pos >= input.size()) return false;
            switch (input[pos++]) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    int code = unicode();
                    if (code < 0) return false;
                    if (code >= 0xD800 && code <= 0xDBFF) {
                        if (pos + 2 > input.size() ||
                            input[pos++] != '\\' || input[pos++] != 'u') return false;
                        int low = unicode();
                        if (low < 0xDC00 || low > 0xDFFF) return false;
                        code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00);
                    } else if (code >= 0xDC00 && code <= 0xDFFF) return false;
                    append_utf8(out, unsigned(code));
                    break;
                }
                default: return false;
            }
        }
        return false;
    }
    bool literal(const char* word) {
        size_t length = std::char_traits<char>::length(word);
        if (input.compare(pos, length, word) != 0) return false;
        pos += length;
        return true;
    }
    bool value(Json& out, int depth) {
        if (depth > 16) return false;
        space();
        if (pos >= input.size()) return false;
        if (input[pos] == '"') {
            out.type = Json::Type::string;
            return parse_string(out.text);
        }
        if (input[pos] == '{') {
            out.type = Json::Type::object;
            ++pos;
            space();
            if (pos < input.size() && input[pos] == '}') { ++pos; return true; }
            do {
                space();
                std::string key;
                if (!parse_string(key)) return false;
                space();
                if (pos >= input.size() || input[pos++] != ':') return false;
                Json child;
                if (!value(child, depth + 1)) return false;
                if (!out.fields.emplace(std::move(key), std::move(child)).second)
                    return false; // ambiguous duplicate fields are never accepted
                space();
                if (pos >= input.size()) return false;
                char next = input[pos++];
                if (next == '}') return true;
                if (next != ',') return false;
            } while (true);
        }
        if (input[pos] == '[') {
            out.type = Json::Type::array;
            ++pos;
            space();
            if (pos < input.size() && input[pos] == ']') { ++pos; return true; }
            do {
                Json child;
                if (!value(child, depth + 1)) return false;
                out.items.push_back(std::move(child));
                space();
                if (pos >= input.size()) return false;
                char next = input[pos++];
                if (next == ']') return true;
                if (next != ',') return false;
            } while (true);
        }
        if (literal("null")) return true;
        if (literal("true")) { out.type = Json::Type::boolean; out.text = "true"; return true; }
        if (literal("false")) { out.type = Json::Type::boolean; out.text = "false"; return true; }
        size_t start = pos;
        if (input[pos] == '-') ++pos;
        if (pos >= input.size()) return false;
        if (input[pos] == '0') ++pos;
        else if (input[pos] >= '1' && input[pos] <= '9')
            while (pos < input.size() && std::isdigit(static_cast<unsigned char>(input[pos])))
                ++pos;
        else return false;
        if (pos < input.size() && input[pos] == '.') {
            ++pos;
            size_t first = pos;
            while (pos < input.size() && std::isdigit(static_cast<unsigned char>(input[pos])))
                ++pos;
            if (pos == first) return false;
        }
        if (pos < input.size() && (input[pos] == 'e' || input[pos] == 'E')) {
            ++pos;
            if (pos < input.size() && (input[pos] == '-' || input[pos] == '+')) ++pos;
            size_t first = pos;
            while (pos < input.size() && std::isdigit(static_cast<unsigned char>(input[pos])))
                ++pos;
            if (pos == first) return false;
        }
        out.type = Json::Type::number;
        out.text = input.substr(start, pos - start);
        return true;
    }
public:
    explicit JsonParser(const std::string& source) : input(source) {}
    bool parse(Json& out) {
        if (input.size() > 256 * 1024 || !value(out, 0)) return false;
        space();
        return pos == input.size();
    }
};

inline std::string json_quote(const std::string& input) {
    const char* hex = "0123456789abcdef";
    std::string out = "\"";
    for (unsigned char ch : input) {
        if (ch == '"' || ch == '\\') { out.push_back('\\'); out.push_back(char(ch)); }
        else if (ch < 32) {
            out += "\\u00";
            out.push_back(hex[ch >> 4]);
            out.push_back(hex[ch & 15]);
        } else out.push_back(char(ch));
    }
    return out + "\"";
}
