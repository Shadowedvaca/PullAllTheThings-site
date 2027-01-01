"""Read the Lua table subset written by GuildSync SavedVariables."""

import re


class LuaParser:
    """
    Minimal Lua table parser for SavedVariables files.

    WoW SavedVariables files are simple Lua assignments like:
        GuildSyncDB = { ... }

    This parser handles the subset of Lua used in SavedVariables:
    - Tables (nested)
    - Strings (double and single quoted)
    - Numbers (int and float)
    - Booleans (true/false)
    - nil
    - Array-style tables (sequential integer keys)
    - Hash-style tables (string keys with ["key"] or key = val syntax)
    """

    @staticmethod
    def parse_file(filepath: str, *, table_name: str = "GuildSyncDB") -> dict:
        """Parse a SavedVariables .lua file and return as Python dict."""
        with open(filepath, "r", encoding="utf-8-sig") as f:
            return LuaParser.parse(f.read(), table_name)

    @staticmethod
    def parse(content: str, table_name: str) -> dict:
        """Read one named table assignment without executing Lua."""
        match = re.search(
            rf"^\s*{re.escape(table_name)}\s*=\s*(\{{.*\}})\s*\Z",
            content,
            re.MULTILINE | re.DOTALL,
        )
        if not match:
            raise ValueError(f"Could not find {table_name} table in file")

        table_str = match.group(1)
        result, end = LuaParser._parse_value(table_str, 0)
        if end != len(table_str):
            raise ValueError("Unexpected data after SavedVariables table")
        return result

    @staticmethod
    def _skip_whitespace_and_comments(s: str, pos: int) -> int:
        """Skip whitespace and Lua comments."""
        while pos < len(s):
            # Skip whitespace
            if s[pos] in " \t\n\r":
                pos += 1
            # Skip line comments
            elif pos + 1 < len(s) and s[pos : pos + 2] == "--":
                if pos + 3 < len(s) and s[pos + 2 : pos + 4] == "[[":
                    # Block comment
                    end = s.find("]]", pos + 4)
                    pos = end + 2 if end != -1 else len(s)
                else:
                    # Line comment
                    end = s.find("\n", pos)
                    pos = end + 1 if end != -1 else len(s)
            else:
                break
        return pos

    @staticmethod
    def _parse_value(s: str, pos: int):
        """Parse a Lua value starting at pos. Returns (value, new_pos)."""
        pos = LuaParser._skip_whitespace_and_comments(s, pos)

        if pos >= len(s):
            return None, pos

        ch = s[pos]

        # Table
        if ch == "{":
            return LuaParser._parse_table(s, pos)

        # String (double-quoted)
        if ch == '"':
            return LuaParser._parse_string(s, pos, '"')

        # String (single-quoted)
        if ch == "'":
            return LuaParser._parse_string(s, pos, "'")

        # Boolean or nil
        for keyword, value in [("true", True), ("false", False), ("nil", None)]:
            if s[pos : pos + len(keyword)] == keyword:
                next_pos = pos + len(keyword)
                if next_pos >= len(s) or not s[next_pos].isalnum():
                    return value, next_pos

        # Number (including negative)
        if ch.isdigit() or ch == "-" or ch == ".":
            return LuaParser._parse_number(s, pos)

        raise ValueError(f"Unexpected character '{ch}' at position {pos}")

    @staticmethod
    def _parse_string(s: str, pos: int, quote: str):
        """Parse a quoted string."""
        pos += 1  # Skip opening quote
        result = []
        while pos < len(s):
            ch = s[pos]
            if ch == "\\":
                pos += 1
                if pos < len(s):
                    esc = s[pos]
                    if esc == "n":
                        result.append("\n")
                    elif esc == "t":
                        result.append("\t")
                    elif esc == "\\":
                        result.append("\\")
                    elif esc == quote:
                        result.append(quote)
                    else:
                        result.append(esc)
                    pos += 1
            elif ch == quote:
                return "".join(result), pos + 1
            else:
                result.append(ch)
                pos += 1
        raise ValueError("Unterminated string")

    @staticmethod
    def _parse_number(s: str, pos: int):
        """Parse a number (int or float)."""
        start = pos
        if s[pos] == "-":
            pos += 1
        while pos < len(s) and (s[pos].isdigit() or s[pos] == "."):
            pos += 1
        num_str = s[start:pos]
        if "." in num_str:
            return float(num_str), pos
        return int(num_str), pos

    @staticmethod
    def _parse_table(s: str, pos: int):
        """Parse a Lua table (array or hash)."""
        pos += 1  # Skip '{'
        result = {}
        array_index = 1
        is_array = True

        while True:
            pos = LuaParser._skip_whitespace_and_comments(s, pos)

            if pos >= len(s):
                raise ValueError("Unterminated table")

            if s[pos] == "}":
                pos += 1
                break

            # Skip commas and semicolons between entries
            if s[pos] in ",;":
                pos += 1
                continue

            # Check for ["key"] = value syntax
            if s[pos] == "[":
                is_array = False
                pos += 1
                pos = LuaParser._skip_whitespace_and_comments(s, pos)
                key, pos = LuaParser._parse_value(s, pos)
                pos = LuaParser._skip_whitespace_and_comments(s, pos)
                if pos < len(s) and s[pos] == "]":
                    pos += 1
                pos = LuaParser._skip_whitespace_and_comments(s, pos)
                if pos < len(s) and s[pos] == "=":
                    pos += 1
                value, pos = LuaParser._parse_value(s, pos)
                result[key] = value

            # Check for key = value syntax (identifier key)
            elif s[pos].isalpha() or s[pos] == "_":
                # Look ahead for '='
                key_start = pos
                while pos < len(s) and (s[pos].isalnum() or s[pos] == "_"):
                    pos += 1
                key = s[key_start:pos]

                pos = LuaParser._skip_whitespace_and_comments(s, pos)

                if pos < len(s) and s[pos] == "=":
                    is_array = False
                    pos += 1
                    value, pos = LuaParser._parse_value(s, pos)
                    result[key] = value
                else:
                    # It was a value, not a key — backtrack and parse as array element
                    pos = key_start
                    value, pos = LuaParser._parse_value(s, pos)
                    result[array_index] = value
                    array_index += 1

            else:
                # Array element
                value, pos = LuaParser._parse_value(s, pos)
                result[array_index] = value
                array_index += 1

        # Convert to list if it's a pure array
        if is_array and result:
            max_key = max((k for k in result.keys() if isinstance(k, int)), default=0)
            if max_key > 0 and all(isinstance(k, int) for k in result.keys()):
                return [result.get(i) for i in range(1, max_key + 1)], pos

        return result, pos
