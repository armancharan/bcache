# Lua

The interpreter that runs `EVAL` and functions: Lua 5.1.5 with the changes that Redis made to it, and the libraries `cjson`, `cmsgpack`, `struct` and `bit`. The files are those that Redis 7.2.17 ships, except:

- `glue.c` is part of bcache. It joins Lua to the server.
- `lua_cjson.c` leaves out one include, which only Solaris needs, and has `decode_array_with_array_mt`.
- `lstrlib.c` ends a match that nests more than 200 deep, and lets `SCRIPT KILL` end a long one.
- `lbaselib.c` does not show where a table or function is in memory.
- `loslib.c` has only `os.clock`. The rest of `os` would let scripts run programs and change files.
- The files that only the `lua` and `luac` programs, or `io`, `debug` and `require`, need are not here.

These changes by bcache are marked `bcache:` in the files, and follow the replies of Redis 8.12.2.

All of it but `glue.c` is under the MIT license, and what Redis changed is under its BSD license. [THIRD-PARTY-NOTICES.md](../THIRD-PARTY-NOTICES.md) has both. [COPYRIGHT](COPYRIGHT) has the notice of Lua. Each library has its own in its file: `lua_cjson.c`, `strbuf.c` and `fpconv.c` by Mark Pulford, `lua_bit.c` by Mike Pall, `lua_struct.c` by Lua.org, `lua_cmsgpack.c` by Salvatore Sanfilippo.
