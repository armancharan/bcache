/* Joins Lua 5.1 to bcache.
 *
 * A script runs on a stack of its own. When it needs something from the server (a command, a look
 * at the clock) it stops where it is, and the call that started or resumed it returns with a
 * number that says what is wanted. The server does that and resumes the script with the answer. So no C
 * code reaches into the server, and a script can stay stopped for as long as the server likes. */
#define _XOPEN_SOURCE 700
#define _DARWIN_C_SOURCE 1
#define _GNU_SOURCE 1
#include <errno.h>
#include <locale.h>
#include <math.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/mman.h>
#include <unistd.h>
#include "lua.h"
#include "lauxlib.h"
#include "lualib.h"
#include "lstate.h"

int luaopen_cjson(lua_State *L);
int luaopen_struct(lua_State *L);
int luaopen_cmsgpack(lua_State *L);
int luaopen_bit(lua_State *L);

/* What a script wants. */
enum { DONE, CALL, LOOK, CHECK, NUMBER, SHA1, PROTO, REPL, REGISTER, LINE, SAY };
enum { EVAL, LIBRARY };

#define STACK (8u<<20)
#define TICK 100000 /* steps between looks at the clock */
#define DEEP 4      /* stack slots that one level of a reply takes */

typedef struct { char *p; size_t n, room; } Text;
typedef struct Engine {
    lua_State *L;
    size_t used;          /* bytes that Lua holds */
    Text out;             /* what is handed to the server: words, a text, or a reply */
    uint64_t *ends; size_t words, ends_room; /* start and end of each word in out */
    int64_t number[3];
    int proto;            /* of the client: 2 or 3 */
    int script_proto;     /* what the script chose */
    int killed, loading;
    int old;              /* it has newproxy, setfenv and getfenv */
    int debug, line, pause; /* a debugger looks on; the line that runs; redis.breakpoint() was called */
    char name[256];       /* of the script or function */
    int refs[2];          /* its keys and arguments, as tables */
    int counts[2];
    const char *answer; size_t answer_len; int code; /* what the server said */
} Engine;

static Engine **engines; static int engine_count;
static Engine *cur; /* the one that runs */

/* ---- changing stacks */

typedef struct { void *sp; } Place;
static Place server_side, script_side;
static char *stack;
void bc_lua_jump(Place *from, Place *to);
static void begin(void);
static void script_main(void) { begin(); for (;;) abort(); }

#if defined(__APPLE__)
#define NAME(x) "_" x
#else
#define NAME(x) x
#endif
#if defined(__aarch64__)
__asm__(".text\n.p2align 2\n.globl " NAME("bc_lua_jump") "\n" NAME("bc_lua_jump") ":\n"
    " sub sp, sp, #160\n stp x19, x20, [sp]\n stp x21, x22, [sp, #16]\n stp x23, x24, [sp, #32]\n"
    " stp x25, x26, [sp, #48]\n stp x27, x28, [sp, #64]\n stp x29, x30, [sp, #80]\n stp d8, d9, [sp, #96]\n"
    " stp d10, d11, [sp, #112]\n stp d12, d13, [sp, #128]\n stp d14, d15, [sp, #144]\n"
    " mov x9, sp\n str x9, [x0]\n ldr x9, [x1]\n mov sp, x9\n"
    " ldp x19, x20, [sp]\n ldp x21, x22, [sp, #16]\n ldp x23, x24, [sp, #32]\n"
    " ldp x25, x26, [sp, #48]\n ldp x27, x28, [sp, #64]\n ldp x29, x30, [sp, #80]\n ldp d8, d9, [sp, #96]\n"
    " ldp d10, d11, [sp, #112]\n ldp d12, d13, [sp, #128]\n ldp d14, d15, [sp, #144]\n"
    " add sp, sp, #160\n ret\n");
static void prepare(void) {
    uint64_t *sp = (uint64_t *)(stack+STACK-160);
    memset(sp, 0, 160);
    sp[11] = (uint64_t)(uintptr_t)script_main; /* x30 */
    script_side.sp = sp;
}
#elif defined(__x86_64__)
__asm__(".text\n.p2align 4\n.globl " NAME("bc_lua_jump") "\n" NAME("bc_lua_jump") ":\n"
    " pushq %rbp\n pushq %rbx\n pushq %r12\n pushq %r13\n pushq %r14\n pushq %r15\n"
    " movq %rsp, (%rdi)\n movq (%rsi), %rsp\n"
    " popq %r15\n popq %r14\n popq %r13\n popq %r12\n popq %rbx\n popq %rbp\n ret\n");
static void prepare(void) {
    uint64_t *sp = (uint64_t *)(stack+STACK-64);
    memset(sp, 0, 64);
    sp[6] = (uint64_t)(uintptr_t)script_main; /* where ret goes; the stack is then as after a call */
    script_side.sp = sp;
}
#else
#error "bcache has no way to change stacks on this processor yet"
#endif

/* Stops the script until the server answers. */
static int ask(int what) {
    cur->number[2] = what;
    bc_lua_jump(&script_side, &server_side);
    return cur->code;
}
static int go(void) {
    bc_lua_jump(&server_side, &script_side);
    return (int)cur->number[2];
}

/* With newproxy, collecting garbage can run a finalizer of a script in the middle of anything: while words are gathered for
   the server, or while its answer is read. What uses either one starts with this. */
static void not_finalizing(lua_State *L) { if (lua_isfinalizing(L)) luaL_error(L, "a finalizer cannot use this function"); }

/* ---- memory and texts */

static void *more(void *ud, void *p, size_t had, size_t want) {
    Engine *e = ud;
    if (want == 0) { free(p); e->used -= had; return NULL; }
    void *q = realloc(p, want);
    if (q) e->used += want-had;
    return q;
}
static void *grown(void *p, size_t n) { void *q = realloc(p, n); if (!q) abort(); return q; }
static void add(Text *t, const char *p, size_t n) {
    if (t->n+n > t->room) {
        size_t room = (t->n+n)*2+64;
#ifdef __APPLE__
        /* Large reallocs can leave the old mapping resident after free. */
        if (t->room >= 1024*1024) {
            char *next = grown(NULL, room);
            if (t->n) memcpy(next, t->p, t->n);
            free(t->p);
            t->p = next;
        } else
#endif
        t->p = grown(t->p, room);
        t->room = room;
    }
    if (n) memcpy(t->p+t->n, p, n);
    t->n += n;
}
static void say(Text *t, const char *s) { add(t, s, strlen(s)); }
static void say_number(Text *t, long long v) {
    char b[24]; int i = 24; unsigned long long u = v < 0 ? 0ULL-(unsigned long long)v : (unsigned long long)v;
    do { b[--i] = (char)('0'+u%10); u /= 10; } while (u);
    if (v < 0) b[--i] = '-';
    add(t, b+i, (size_t)(24-i));
}
/* A line must stay one. */
static void say_line(Text *t, const char *p, size_t n) {
    size_t at = t->n;
    add(t, p, n);
    for (; at < t->n; at++) if (t->p[at] == '\r' || t->p[at] == '\n') t->p[at] = ' ';
}
static void clear(Engine *e) { e->out.n = 0; e->words = 0; }
static void add_word(Engine *e, const char *p, size_t n) {
    if (e->words*2+2 > e->ends_room) { e->ends_room = e->words*4+16; e->ends = grown(e->ends, e->ends_room*sizeof(uint64_t)); }
    e->ends[e->words*2] = e->out.n;
    add(&e->out, p, n);
    e->ends[e->words*2+1] = e->out.n;
    e->words++;
}

/* ---- errors: tables with the field err, which starts with a code */

static void push_error(lua_State *L, const char *p, size_t n) {
    const char *code = "ERR"; size_t code_len = 3;
    if (cur && cur->debug && !lua_isfinalizing(L)) {
        /* What p points to may be gone when the server has heard of it. */
        lua_pushlstring(L, p, n);
        clear(cur); say(&cur->out, "<error> "); add(&cur->out, p, n);
        cur->number[0] = 0; ask(SAY);
        p = lua_tostring(L, -1);
        cur->debug = 0; push_error(L, p, n); cur->debug = 1;
        lua_remove(L, -2);
        return;
    }
    if (n && p[0] == '-') {
        const char *gap = memchr(p, ' ', n);
        if (gap) { code = p+1; code_len = (size_t)(gap-p-1); n -= (size_t)(gap+1-p); p = gap+1; }
        else { p++; n--; }
    }
    while (n && (p[0] == '\r' || p[0] == '\n')) { p++; n--; }
    while (n && (p[n-1] == '\r' || p[n-1] == '\n')) n--;
    lua_newtable(L);
    lua_pushlstring(L, code, code_len);
    lua_pushliteral(L, " ");
    lua_pushlstring(L, p, n);
    lua_concat(L, 3);
    lua_setfield(L, -2, "err");
}
static int fail(lua_State *L, const char *text) { push_error(L, text, strlen(text)); return lua_error(L); }
static void mark_counted(lua_State *L) { lua_pushboolean(L, 1); lua_setfield(L, -2, "ignore_error_stats_update"); }

/* Runs where an error is raised: notes the place. */
static int on_error(lua_State *L) {
    lua_Debug at;
    int found = lua_getstack(L, 1, &at) && lua_getinfo(L, "nSl", &at);
    if (found && strcmp(at.what, "C") == 0) found = lua_getstack(L, 2, &at) && lua_getinfo(L, "nSl", &at);
    if (!lua_istable(L, 1)) {
        lua_newtable(L);
        lua_pushliteral(L, "ERR ");
        lua_getfield(L, LUA_REGISTRYINDEX, "bcache.tostring"); lua_pushvalue(L, 1); lua_call(L, 1, 1);
        if (!lua_isstring(L, -1)) { lua_pop(L, 1); lua_pushliteral(L, "?"); }
        lua_concat(L, 2);
        lua_setfield(L, -2, "err");
        lua_replace(L, 1);
    }
    lua_settop(L, 1);
    if (found) {
        lua_pushstring(L, at.source); lua_setfield(L, 1, "source");
        lua_pushinteger(L, at.currentline); lua_setfield(L, 1, "line");
    }
    return 1;
}

/* ---- from a reply to Lua */

static const char *line_end(const char *p, const char *end) { while (p < end && *p != '\r') p++; return p; }
static long long number_at(const char *p, const char *end) {
    int minus = p < end && *p == '-'; unsigned long long v = 0;
    if (minus || (p < end && *p == '+')) p++;
    for (; p < end && *p >= '0' && *p <= '9'; p++) v = v*10+(unsigned long long)(*p-'0');
    return minus ? (long long)(0ULL-v) : (long long)v;
}
/* Reads one value and gives where the next one starts. L is NULL when the value is not wanted. */
static const char *read_value(lua_State *L, const char *p, const char *end) {
    if (p >= end) { if (L) lua_pushnil(L); return end; }
    char kind = *p++;
    const char *e = line_end(p, end), *next = e+2 > end ? end : e+2;
    if (L) luaL_checkstack(L, 6, "a reply is too deep");
    switch (kind) {
    case ':': if (L) lua_pushnumber(L, (lua_Number)number_at(p, e)); return next;
    case '+': if (L) { lua_newtable(L); lua_pushlstring(L, p, (size_t)(e-p)); lua_setfield(L, -2, "ok"); } return next;
    case '-': if (L) { push_error(L, p-1, (size_t)(e-p)+1); mark_counted(L); } return next;
    case '_': if (L) lua_pushnil(L); return next;
    case '#': if (L) lua_pushboolean(L, *p == 't'); return next;
    case ',': if (L) {
        char b[64]; size_t n = (size_t)(e-p) < 63 ? (size_t)(e-p) : 63; memcpy(b, p, n); b[n] = 0;
        lua_newtable(L); lua_pushnumber(L, strtod(b, NULL)); lua_setfield(L, -2, "double"); } return next;
    case '(': if (L) { lua_newtable(L); lua_pushlstring(L, p, (size_t)(e-p)); lua_setfield(L, -2, "big_number"); } return next;
    case '$': case '=': {
        long long n = number_at(p, e);
        if (n < 0) { if (L) lua_pushboolean(L, 0); return next; }
        if (n > end-next) n = end-next;
        if (L && kind == '$') lua_pushlstring(L, next, (size_t)n);
        else if (L) {
            size_t skip = n >= 4 ? 4 : 0;
            lua_newtable(L); lua_newtable(L);
            lua_pushlstring(L, next+skip, (size_t)n-skip); lua_setfield(L, -2, "string");
            lua_pushlstring(L, next, skip ? 3 : 0); lua_setfield(L, -2, "format");
            lua_setfield(L, -2, "verbatim_string");
        }
        return next+n+2 > end ? end : next+n+2; }
    case '*': case '>': {
        long long n = number_at(p, e);
        if (n < 0) { if (L) lua_pushboolean(L, 0); return next; }
        if (L) lua_createtable(L, n < 1000000 ? (int)n : 1000000, 0);
        for (long long i = 1; i <= n; i++) {
            next = read_value(L, next, end);
            if (L) lua_rawseti(L, -2, (int)i);
        }
        return next; }
    case '%': case '~': {
        long long n = number_at(p, e);
        if (L) { lua_newtable(L); lua_newtable(L); }
        for (long long i = 0; i < n; i++) {
            next = read_value(L, next, end);
            if (kind == '%') next = read_value(L, next, end); else if (L) lua_pushboolean(L, 1);
            if (L) lua_settable(L, -3);
        }
        if (L) lua_setfield(L, -2, kind == '%' ? "map" : "set");
        return next; }
    case '|': {
        long long n = number_at(p, e);
        for (long long i = 0; i < 2*n; i++) next = read_value(NULL, next, end);
        return read_value(L, next, end); }
    default: if (L) lua_pushnil(L); return next;
    }
}

/* ---- from Lua to a reply */

/* Puts a number with a fraction into text as the server does. */
static void say_double(Engine *e, Text *t, double v) {
    memcpy(&e->number[0], &v, 8);
    ask(NUMBER);
    add(t, e->answer, e->answer_len);
}
static void say_bulk(Text *t, const char *p, size_t n) { say(t, "$"); say_number(t, (long long)n); say(t, "\r\n"); add(t, p, n); say(t, "\r\n"); }
static void say_none(Engine *e, Text *t) { say(t, e->proto == 3 ? "_\r\n" : "$-1\r\n"); }
/* Puts a head before what was added since `at`. */
static void put_head(Text *t, size_t at, char kind, long long n) {
    Text h = {0}; char k[2] = {kind, 0};
    say(&h, k); say_number(&h, n); say(&h, "\r\n");
    size_t len = h.n;
    add(t, h.p, len);
    memmove(t->p+at+len, t->p+at, t->n-len-at);
    memcpy(t->p+at, h.p, len);
    free(h.p);
}
static int field(lua_State *L, const char *name) { lua_pushstring(L, name); lua_rawget(L, -2); return lua_type(L, -1); }
/* Adds the value on top of the stack to a reply, and takes it off. */
static void write_value(Engine *e, lua_State *L, Text *t) {
    if (!lua_checkstack(L, DEEP)) { say(t, "-ERR reached lua stack limit\r\n"); lua_pop(L, 1); return; }
    size_t n; const char *p;
    switch (lua_type(L, -1)) {
    case LUA_TSTRING: p = lua_tolstring(L, -1, &n); say_bulk(t, p, n); break;
    case LUA_TBOOLEAN: {
        int yes = lua_toboolean(L, -1);
        if (e->script_proto == 2) { if (yes) say(t, ":1\r\n"); else say_none(e, t); }
        else if (e->proto == 3) say(t, yes ? "#t\r\n" : "#f\r\n"); else say(t, yes ? ":1\r\n" : ":0\r\n");
        break; }
    case LUA_TNUMBER: say(t, ":"); say_number(t, (long long)lua_tonumber(L, -1)); say(t, "\r\n"); break;
    case LUA_TTABLE:
        if (field(L, "err") == LUA_TSTRING) {
            p = lua_tostring(L, -1); n = strlen(p);
            while (n && (p[n-1] == '\r' || p[n-1] == '\n')) n--;
            say(t, "-"); say_line(t, p, n); say(t, "\r\n"); lua_pop(L, 2); return;
        }
        lua_pop(L, 1);
        if (field(L, "ok") == LUA_TSTRING) { p = lua_tostring(L, -1); say(t, "+"); say_line(t, p, strlen(p)); say(t, "\r\n"); lua_pop(L, 2); return; }
        lua_pop(L, 1);
        if (field(L, "double") == LUA_TNUMBER) {
            Text b = {0}; say_double(e, &b, lua_tonumber(L, -1));
            if (e->proto == 3) { say(t, ","); add(t, b.p, b.n); say(t, "\r\n"); } else say_bulk(t, b.p, b.n);
            free(b.p); lua_pop(L, 2); return;
        }
        lua_pop(L, 1);
        if (field(L, "big_number") == LUA_TSTRING) {
            p = lua_tolstring(L, -1, &n);
            if (e->proto == 3) say(t, "("); else { say(t, "$"); say_number(t, (long long)n); say(t, "\r\n"); }
            say_line(t, p, n); say(t, "\r\n"); lua_pop(L, 2); return;
        }
        lua_pop(L, 1);
        if (field(L, "verbatim_string") == LUA_TTABLE) {
            if (field(L, "format") == LUA_TSTRING) {
                lua_pushliteral(L, "string"); lua_rawget(L, -3);
                if (lua_type(L, -1) == LUA_TSTRING) {
                    const char *form = lua_tostring(L, -2); char f[4] = "   ";
                    for (int i = 0; i < 3 && form[i]; i++) f[i] = form[i];
                    p = lua_tolstring(L, -1, &n);
                    if (e->proto == 3) { say(t, "="); say_number(t, (long long)n+4); say(t, "\r\n"); add(t, f, 3); say(t, ":"); add(t, p, n); say(t, "\r\n"); }
                    else say_bulk(t, p, n);
                    lua_pop(L, 4); return;
                }
                lua_pop(L, 1);
            }
            lua_pop(L, 1);
        }
        lua_pop(L, 1);
        for (int k = 0; k < 2; k++) {
            if (field(L, k ? "set" : "map") == LUA_TTABLE) {
                size_t at = t->n; long long c = 0;
                lua_pushnil(L);
                while (lua_next(L, -2)) {
                    if (k) lua_pop(L, 1);
                    lua_pushvalue(L, k ? -1 : -2);
                    write_value(e, L, t);
                    if (!k) write_value(e, L, t);
                    c++;
                }
                put_head(t, at, e->proto == 3 ? (k ? '~' : '%') : '*', e->proto == 3 || k ? c : 2*c);
                lua_pop(L, 2); return;
            }
            lua_pop(L, 1);
        }
        {
            size_t at = t->n; int c = 0;
            for (;;) {
                lua_rawgeti(L, -1, c+1);
                if (lua_type(L, -1) == LUA_TNIL) { lua_pop(L, 1); break; }
                write_value(e, L, t);
                c++;
            }
            put_head(t, at, '*', c);
        }
        break;
    default: say_none(e, t);
    }
    lua_pop(L, 1);
}

/* ---- what scripts call */

/* Hands the arguments over as words. False: an error is on the stack. */
static int take_words(lua_State *L) {
    Engine *e = cur; int n = lua_gettop(L), j;
    not_finalizing(L);
    clear(e);
    if (n == 0) { push_error(L, "Please specify at least one argument for this redis lib call", 60); return 0; }
    for (j = 1; j <= n; j++) {
        if (lua_type(L, j) == LUA_TNUMBER) {
            double v = lua_tonumber(L, j); long long w = 0;
            int whole = v > -9223372036854775808.0/2 && v < 9223372036854775807.0/2 && (double)(w = (long long)v) == v;
            Text b = {0};
            /* Lua command arguments are strings. Preserve the sign bit of
             * NaN here, without changing RESP double reply formatting. */
            if (whole) say_number(&b, w);
            else if (isnan(v)) say(&b, signbit(v) ? "-nan" : "nan");
            else say_double(e, &b, v);
            add_word(e, b.p, b.n); free(b.p);
        } else {
            size_t len; const char *p = lua_tolstring(L, j, &len);
            if (!p) break;
            add_word(e, p, len);
        }
    }
    lua_settop(L, 0);
    if (j <= n) { static const char w[] = "Lua redis lib command arguments must be strings or integers"; push_error(L, w, sizeof w-1); return 0; }
    return 1;
}
static int command(lua_State *L, int raises) {
    Engine *e = cur;
    if (!take_words(L)) return raises ? lua_error(L) : 1;
    int code = ask(CALL);
    if (code == 1) { push_error(L, e->answer, e->answer_len); mark_counted(L); }
    else {
        raises = raises && e->answer_len && e->answer[0] == '-';
        if (e->debug) { /* the server is asked again while this is read */
            lua_pushlstring(L, e->answer, e->answer_len);
            size_t n; const char *p = lua_tolstring(L, -1, &n);
            read_value(L, p, p+n); lua_remove(L, -2);
            clear(e); add(&e->out, p, n); e->number[0] = 2; ask(SAY);
        } else read_value(L, e->answer, e->answer+e->answer_len);
    }
    return raises ? lua_error(L) : 1;
}
static int l_call(lua_State *L) { return command(L, 1); }
static int l_pcall(lua_State *L) { return command(L, 0); }
/* pcall that gives the text of an error, not its table. */
static int l_protected(lua_State *L) {
    int n = lua_gettop(L);
    lua_pushboolean(L, 1); lua_insert(L, 1);
    if (lua_pcall(L, n-1, LUA_MULTRET, 0)) {
        lua_remove(L, 1);
        if (lua_istable(L, -1)) { lua_getfield(L, -1, "err"); if (lua_isstring(L, -1)) lua_replace(L, -2); }
        lua_pushboolean(L, 0); lua_insert(L, 1);
    }
    return lua_gettop(L);
}
static int l_sha1hex(lua_State *L) {
    if (lua_gettop(L) != 1) return fail(L, "wrong number of arguments");
    not_finalizing(L);
    size_t n; const char *p = lua_tolstring(L, 1, &n);
    clear(cur); if (p) add(&cur->out, p, n);
    ask(SHA1);
    lua_pushlstring(L, cur->answer, cur->answer_len);
    return 1;
}
static int one_text(lua_State *L) {
    static const char w[] = "wrong number or type of arguments";
    if (lua_gettop(L) == 1 && lua_type(L, 1) == LUA_TSTRING) return 1;
    push_error(L, w, sizeof w-1);
    return 0;
}
static int l_error_reply(lua_State *L) {
    if (!one_text(L)) return 1;
    const char *p = lua_tostring(L, 1);
    if (p[0] != '-') p = lua_pushfstring(L, "-%s", p);
    push_error(L, p, strlen(p));
    return 1;
}
static int l_status_reply(lua_State *L) {
    if (!one_text(L)) return 1;
    lua_newtable(L); lua_pushvalue(L, 1); lua_setfield(L, -2, "ok");
    return 1;
}
static int l_set_repl(lua_State *L) {
    if (lua_gettop(L) != 1) return fail(L, "redis.set_repl() requires one argument.");
    int v = (int)lua_tonumber(L, 1);
    if (v&~3) return fail(L, "Invalid replication flags. Use REPL_AOF, REPL_REPLICA, REPL_ALL or REPL_NONE.");
    not_finalizing(L);
    cur->number[0] = v; ask(REPL);
    return 0;
}
static int l_setresp(lua_State *L) {
    if (lua_gettop(L) != 1) return fail(L, "redis.setresp() requires one argument.");
    int v = (int)lua_tonumber(L, 1);
    if (v != 2 && v != 3) return fail(L, "RESP version must be 2 or 3.");
    not_finalizing(L);
    cur->script_proto = v; cur->number[0] = v; ask(PROTO);
    return 0;
}
static int l_check(lua_State *L) {
    if (!take_words(L)) return lua_error(L);
    int code = ask(CHECK);
    if (code == 2) return fail(L, "Invalid command passed to redis.acl_check_cmd()");
    if (code == 3) return fail(L, "Wrong number of args for redis.acl_check_cmd()");
    lua_pushboolean(L, code);
    return 1;
}
static int loud = 2; /* loglevel: the least that is shown */
void bc_lua_loud(int32_t level) { loud = level; }
static int l_log(lua_State *L) {
    int n = lua_gettop(L);
    if (n < 2) return fail(L, "redis.log() requires two arguments or more.");
    if (!lua_isnumber(L, 1)) return fail(L, "First argument must be a number (log level).");
    int level = (int)lua_tonumber(L, 1);
    if (level < 0 || level > 3) return fail(L, "Invalid log level.");
    if (level < loud) return 0;
    for (int j = 2; j <= n; j++) lua_tostring(L, j); /* may collect garbage, so t comes later */
    Text t = {0};
    for (int j = 2; j <= n; j++) {
        size_t len; const char *p = lua_tolstring(L, j, &len);
        if (p) { if (j > 2) say(&t, " "); add(&t, p, len); }
    }
    say(&t, "\n");
    for (size_t at = 0; at < t.n;) { ssize_t w = write(2, t.p+at, t.n-at); if (w <= 0) break; at += (size_t)w; }
    free(t.p);
    return 0;
}
static int l_no(lua_State *L) { lua_pushboolean(L, 0); return 1; }
static int l_yes(lua_State *L) { lua_pushboolean(L, 1); return 1; }

/* ---- what the debugger asks, see debugger.blood */

static void say_quoted(Text *t, const char *p, size_t n) {
    static const char plain[] = "\\\"\n\r\t\a\b", names[] = "\\\"nrtab";
    say(t, "\"");
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)p[i];
        const char *q = c ? strchr(plain, c) : NULL;
        if (q) { char two[2] = {'\\', names[q-plain]}; add(t, two, 2); }
        else if (c >= 32 && c < 127) add(t, p+i, 1);
        else { char four[4] = {'\\', 'x', "0123456789abcdef"[c>>4], "0123456789abcdef"[c&15]}; add(t, four, 4); }
    }
    say(t, "\"");
}
#define DEEPEST 10
/* Adds a value as Lua would write it. A table whose keys come as 1, 2, 3 is shown without them. */
static void show(Text *t, lua_State *L, int at, int depth) {
    char b[64]; size_t n; const char *p;
    if (at < 0) at = lua_gettop(L)+at+1;
    if (depth == DEEPEST || !lua_checkstack(L, 4)) { say(t, "<max recursion level reached! Nested table?>"); return; }
    switch (lua_type(L, at)) {
    case LUA_TSTRING: p = lua_tolstring(L, at, &n); say_quoted(t, p, n); return;
    case LUA_TBOOLEAN: say(t, lua_toboolean(L, at) ? "true" : "false"); return;
    case LUA_TNUMBER: snprintf(b, sizeof b, "%g", (double)lua_tonumber(L, at)); say(t, b); return;
    case LUA_TNIL: say(t, "nil"); return;
    case LUA_TTABLE: {
        int next = 1, list = 1;
        for (lua_pushnil(L); lua_next(L, at); lua_pop(L, 1))
            if (list && (lua_type(L, -2) != LUA_TNUMBER || lua_tonumber(L, -2) != next++)) list = 0;
        say(t, "{");
        next = 0;
        for (lua_pushnil(L); lua_next(L, at); lua_pop(L, 1)) {
            if (next++) say(t, "; ");
            if (!list) { say(t, "["); show(t, L, -2, depth+1); say(t, "]="); }
            show(t, L, -1, depth+1);
        }
        say(t, "}");
        return; }
    default:
        snprintf(b, sizeof b, "\"%s@%p\"", lua_type(L, at) == LUA_TLIGHTUSERDATA ? "light-userdata" : lua_typename(L, lua_type(L, at)), lua_topointer(L, at));
        say(t, b);
    }
}
/* One word: what is said of the value on top of the stack, which goes. */
static void show_word(lua_State *L, const char *before, const char *name) {
    Text t = {0};
    say(&t, before);
    if (name) { say(&t, name); say(&t, " = "); }
    show(&t, L, -1, 0);
    add_word(cur, t.p, t.n);
    free(t.p); lua_pop(L, 1);
}
static void word(const char *s) { add_word(cur, s, strlen(s)); }
static void one_local(lua_State *L, const char *wanted) {
    lua_Debug at; const char *name;
    for (int level = 0; lua_getstack(L, level, &at); level++)
        for (int i = 1; (name = lua_getlocal(L, &at, i)); i++) {
            if (!strcmp(name, wanted)) { show_word(L, "<value> ", NULL); return; }
            lua_pop(L, 1);
        }
    if (!strcmp(wanted, "KEYS") || !strcmp(wanted, "ARGV")) { lua_getglobal(L, wanted); show_word(L, "<value> ", NULL); }
    else word("No such variable.");
}
static void all_locals(lua_State *L) {
    lua_Debug at; const char *name; int found = 0;
    if (lua_getstack(L, 0, &at)) for (int i = 1; (name = lua_getlocal(L, &at, i)); i++) {
        if (strstr(name, "(*temporary)")) { lua_pop(L, 1); continue; }
        show_word(L, "<value> ", name); found = 1;
    }
    if (!found) word("No local variables in the current context.");
}
/* For each call that is open: a word about it, and one with its line. */
static void trace(lua_State *L) {
    lua_Debug at; char b[24];
    for (int level = 0; lua_getstack(L, level, &at); level++) {
        lua_getinfo(L, "Snl", &at);
        if (!strstr(at.short_src, "user_script")) continue;
        Text t = {0};
        say(&t, level ? "From " : "In "); say(&t, at.name ? at.name : "top level"); say(&t, ":");
        add_word(cur, t.p, t.n); free(t.p);
        snprintf(b, sizeof b, "%d", at.currentline); word(b);
    }
}
/* Runs code that the client typed: a value, or else a statement. */
static void run_typed(lua_State *L, const char *p, size_t n) {
    int top = lua_gettop(L), good;
    lua_pushlstring(L, p, n);
    lua_pushliteral(L, "return "); lua_pushvalue(L, -2); lua_concat(L, 2);
    p = lua_tolstring(L, -1, &n);
    good = !luaL_loadbuffer(L, p, n, "@ldb_eval");
    if (!good) { p = lua_tolstring(L, top+1, &n); good = !luaL_loadbuffer(L, p, n, "@ldb_eval"); }
    good = good && !lua_pcall(L, 0, 1, 0);
    clear(cur);
    if (good) show_word(L, "<retval> ", NULL);
    else {
        Text t = {0};
        p = lua_tostring(L, -1);
        say(&t, "<error> "); say(&t, p ? p : "(error object is not a string)");
        add_word(cur, t.p, t.n); free(t.p);
    }
    lua_settop(L, top);
}
/* redis.call with the words that the client typed. The server logs what comes of it. */
static void call_typed(lua_State *L, const char *p, size_t len) {
    int top = lua_gettop(L), n;
    read_value(L, p, p+len);
    n = (int)lua_objlen(L, -1);
    if (lua_checkstack(L, n+2)) {
        lua_getglobal(L, "redis"); lua_getfield(L, -1, "call");
        for (int i = 1; i <= n; i++) lua_rawgeti(L, top+1, i);
        lua_pcall(L, n, 1, 0);
    }
    lua_settop(L, top);
    clear(cur);
}
enum { ON, STOP, LOCAL, LOCALS, TRACE, TYPED, TYPED_CALL };
/* Before each line: the server may stop here, and then asks for this and that until it lets the script go on. */
static void on_line(lua_State *L, lua_Debug *ar) {
    Engine *e = cur;
    int counted = ar->event == LUA_HOOKCOUNT;
    if (lua_isfinalizing(L)) return;
    lua_getstack(L, 0, ar); lua_getinfo(L, "Sl", ar);
    e->line = ar->currentline;
    if (!strstr(ar->short_src, "user_script")) return;
    e->number[0] = e->line; e->number[1] = (e->pause ? 1 : 0)|(counted ? 2 : 0);
    e->pause = 0;
    for (;;) {
        int what = ask(LINE);
        if (what == ON) return;
        if (what == STOP) { push_error(L, e->answer, e->answer_len); lua_error(L); }
        clear(e);
        lua_pushlstring(L, e->answer, e->answer_len);
        size_t n; const char *p = lua_tolstring(L, -1, &n);
        if (what == LOCAL) one_local(L, p);
        else if (what == LOCALS) all_locals(L);
        else if (what == TRACE) trace(L);
        else if (what == TYPED) run_typed(L, p, n);
        else call_typed(L, p, n);
        lua_pop(L, 1);
        e->number[1] = 4;
    }
}
static int l_breakpoint(lua_State *L) { cur->pause = cur->debug; lua_pushboolean(L, cur->debug); return 1; }
static int l_debug(lua_State *L) {
    if (!cur->debug || lua_isfinalizing(L)) return 0;
    Text t = {0}; int n = lua_gettop(L);
    say(&t, "<debug> line "); say_number(&t, cur->line); say(&t, ": ");
    for (int i = 1; i <= n; i++) { if (i > 1) say(&t, ", "); show(&t, L, i, 0); }
    clear(cur); add(&cur->out, t.p, t.n); free(t.p);
    cur->number[0] = 1; ask(SAY);
    return 0;
}

/* The numbers of lrand48, so that scripts get the same ones as in Redis. */
static uint64_t dice = 0x1234ABCD330EULL;
static int l_random(lua_State *L) {
    dice = (dice*0x5DEECE66DULL+0xB)&0xFFFFFFFFFFFFULL;
    lua_Number r = (lua_Number)((int32_t)(dice>>17)%INT32_MAX)/(lua_Number)INT32_MAX;
    int low = 1, high;
    switch (lua_gettop(L)) {
    case 0: lua_pushnumber(L, r); return 1;
    case 1: high = luaL_checkint(L, 1); luaL_argcheck(L, 1 <= high, 1, "interval is empty"); lua_pushnumber(L, floor(r*high)+1); return 1;
    case 2: low = luaL_checkint(L, 1); high = luaL_checkint(L, 2); luaL_argcheck(L, low <= high, 2, "interval is empty");
        lua_pushnumber(L, floor(r*((double)high-low+1))+low); return 1;
    default: return luaL_error(L, "wrong number of arguments");
    }
}
static int l_randomseed(lua_State *L) { dice = ((uint64_t)(uint32_t)luaL_checkint(L, 1)<<16)|0x330E; return 0; }

/* ---- functions */

static const char *const FLAGS[] = {"no-writes", "allow-oom", "allow-stale", "no-cluster", "allow-cross-slot-keys"};
static int l_register(lua_State *L) {
    Engine *e = cur; int n = lua_gettop(L); int64_t flags = 0; int ref = LUA_NOREF, name = 0, about = 0;
    const char *wrong = NULL;
    not_finalizing(L);
    if (!e->loading) return fail(L, "redis.register_function can only be called on FUNCTION LOAD command");
    if (n < 1 || n > 2) return fail(L, "wrong number of arguments to redis.register_function");
    if (n == 2) {
        if (!lua_isstring(L, 1)) return fail(L, "first argument to redis.register_function must be a string");
        if (!lua_isfunction(L, 2)) return fail(L, "second argument to redis.register_function must be a function");
        ref = luaL_ref(L, LUA_REGISTRYINDEX);
        name = 1;
    } else {
        if (!lua_istable(L, 1)) return fail(L, "calling redis.register_function with a single argument is only applicable to Lua table (representing named arguments).");
        lua_settop(L, 4); /* 1 the table, 2 the name, 3 the description, 4 the callback */
        lua_pushnil(L);
        while (!wrong && lua_next(L, 1)) {
            if (!lua_isstring(L, -2)) { wrong = "named argument key given to redis.register_function is not a string"; break; }
            lua_pushvalue(L, -2);
            const char *k = lua_tostring(L, -1);
            if (!strcasecmp(k, "function_name")) {
                if (!lua_isstring(L, -2)) { wrong = "function_name argument given to redis.register_function must be a string"; break; }
                lua_pushvalue(L, -2); lua_replace(L, 2); name = 2;
            } else if (!strcasecmp(k, "description")) {
                if (!lua_isstring(L, -2)) { wrong = "description argument given to redis.register_function must be a string"; break; }
                lua_pushvalue(L, -2); lua_replace(L, 3); about = 3;
            } else if (!strcasecmp(k, "callback")) {
                if (!lua_isfunction(L, -2)) { wrong = "callback argument given to redis.register_function must be a function"; break; }
                lua_pushvalue(L, -2); lua_replace(L, 4);
            } else if (!strcasecmp(k, "flags")) {
                if (!lua_istable(L, -2)) { wrong = "flags argument to redis.register_function must be a table representing function flags"; break; }
                for (int j = 1; !wrong; j++) {
                    lua_pushinteger(L, j); lua_gettable(L, -3);
                    if (lua_isnil(L, -1)) { lua_pop(L, 1); break; }
                    int bit = -1;
                    if (lua_isstring(L, -1)) { const char *f = lua_tostring(L, -1); for (int i = 0; i < 5; i++) if (!strcasecmp(f, FLAGS[i])) bit = i; }
                    if (bit < 0) wrong = "unknown flag given"; else flags |= 1<<bit;
                    lua_pop(L, 1);
                }
                if (wrong) break;
            } else { wrong = "unknown argument given to redis.register_function"; break; }
            lua_pop(L, 2);
        }
        if (!wrong && !name) wrong = "redis.register_function must get a function name argument";
        if (!wrong && lua_isnil(L, 4)) wrong = "redis.register_function must get a callback argument";
        if (wrong) return fail(L, wrong);
        lua_pushvalue(L, 4);
        ref = luaL_ref(L, LUA_REGISTRYINDEX);
    }
    size_t len; const char *p;
    clear(e);
    p = lua_tolstring(L, name, &len); add_word(e, p, len);
    if (about) { p = lua_tolstring(L, about, &len); add_word(e, p, len); }
    e->number[0] = ref; e->number[1] = flags;
    if (ask(REGISTER)) {
        luaL_unref(L, LUA_REGISTRYINDEX, ref);
        push_error(L, e->answer, e->answer_len);
        return lua_error(L);
    }
    return 0;
}

/* ---- a state */

static int l_unknown(lua_State *L) {
    if (!lua_isstring(L, 2)) return luaL_error(L, "Second argument to luaProtectedTableError must be a string or number");
    return luaL_error(L, "Script attempted to access nonexistent global variable '%s'", lua_tostring(L, 2));
}
/* The table on top complains about names it does not have. */
static void strict(lua_State *L) { lua_newtable(L); lua_pushcfunction(L, l_unknown); lua_setfield(L, -2, "__index"); lua_setmetatable(L, -2); }
/* The table on top, and all that it leads to, cannot be changed. */
static void lock(lua_State *L) {
    if (lua_isreadonlytable(L, -1)) return;
    lua_enablereadonlytable(L, -1, 1);
    luaL_checkstack(L, 4, NULL);
    lua_pushnil(L);
    while (lua_next(L, -2)) { if (lua_istable(L, -1)) lock(L); lua_pop(L, 1); }
    if (lua_getmetatable(L, -1)) { lock(L); lua_pop(L, 1); }
}
static void lock_meta(lua_State *L) { if (lua_getmetatable(L, -1)) { lock(L); lua_pop(L, 1); } lua_pop(L, 1); }
static void library(lua_State *L, const char *name, lua_CFunction open) { lua_pushcfunction(L, open); lua_pushstring(L, name); lua_call(L, 1, 0); }
static void has(lua_State *L, const char *name, lua_CFunction f) { lua_pushcfunction(L, f); lua_setfield(L, -2, name); }
static void is(lua_State *L, const char *name, double v) { lua_pushnumber(L, v); lua_setfield(L, -2, name); }
static void log_and_version(lua_State *L) {
    has(L, "log", l_log);
    is(L, "LOG_DEBUG", 0); is(L, "LOG_VERBOSE", 1); is(L, "LOG_NOTICE", 2); is(L, "LOG_WARNING", 3);
    is(L, "REDIS_VERSION_NUM", 0x080c02); lua_pushliteral(L, "8.12.2"); lua_setfield(L, -2, "REDIS_VERSION");
}
static const char *const GONE[] = {"dofile", "loadfile", "print", "debug", "newproxy", "setfenv", "getfenv"};
enum { OLD_NAMES = 3 }; /* the last ones stay with lua-enable-deprecated-api */
/* What scripts find in the globals when they start. Runs protected. */
static int furnish(lua_State *L) {
    int kind = (int)lua_tointeger(L, 1), old = (int)lua_tointeger(L, 2);
    library(L, "", luaopen_base);
    library(L, LUA_TABLIBNAME, luaopen_table);
    library(L, LUA_STRLIBNAME, luaopen_string);
    library(L, LUA_MATHLIBNAME, luaopen_math);
    library(L, LUA_OSLIBNAME, luaopen_os);
    library(L, "cjson", luaopen_cjson);
    library(L, "struct", luaopen_struct);
    library(L, "cmsgpack", luaopen_cmsgpack);
    library(L, "bit", luaopen_bit);
    lua_settop(L, 0);
    for (size_t i = 0; i < sizeof GONE/sizeof *GONE-(old ? OLD_NAMES : 0); i++) { lua_pushnil(L); lua_setglobal(L, GONE[i]); }
    lua_getglobal(L, "tostring"); lua_setfield(L, LUA_REGISTRYINDEX, "bcache.tostring");
    lua_pushcfunction(L, l_protected); lua_setglobal(L, "pcall");
    lua_getglobal(L, "math"); has(L, "random", l_random); has(L, "randomseed", l_randomseed); lua_pop(L, 1);
    lua_newtable(L);
    has(L, "call", l_call); has(L, "pcall", l_pcall);
    log_and_version(L);
    has(L, "setresp", l_setresp); has(L, "sha1hex", l_sha1hex);
    has(L, "error_reply", l_error_reply); has(L, "status_reply", l_status_reply);
    has(L, "set_repl", l_set_repl); has(L, "acl_check_cmd", l_check);
    is(L, "REPL_NONE", 0); is(L, "REPL_AOF", 1); is(L, "REPL_SLAVE", 2); is(L, "REPL_REPLICA", 2); is(L, "REPL_ALL", 3);
    if (kind == EVAL) { has(L, "breakpoint", l_breakpoint); has(L, "debug", l_debug); has(L, "replicate_commands", l_yes); }
    lua_setglobal(L, "redis");
    if (kind == LIBRARY) {
        /* While a library loads, it finds only this. */
        lua_newtable(L);
        lua_newtable(L); has(L, "register_function", l_register); log_and_version(L); strict(L);
        lua_setfield(L, -2, "redis");
        strict(L); lock(L);
        lua_setfield(L, LUA_REGISTRYINDEX, "bcache.loading");
    }
    lua_pushvalue(L, LUA_GLOBALSINDEX);
    strict(L); lock(L);
    if (kind == LIBRARY) {
        lua_setfield(L, LUA_REGISTRYINDEX, "bcache.running");
        lua_newtable(L); lua_newtable(L);
        lua_getfield(L, LUA_REGISTRYINDEX, "bcache.running"); lua_setfield(L, -2, "__index");
        lua_enablereadonlytable(L, -1, 1);
        lua_setmetatable(L, -2);
        lua_enablereadonlytable(L, -1, 1);
        lua_pushvalue(L, -1); lua_setfield(L, LUA_REGISTRYINDEX, "bcache.globals");
        lua_replace(L, LUA_GLOBALSINDEX);
    } else lua_pop(L, 1);
    lua_pushliteral(L, ""); lock_meta(L);
    lua_pushnumber(L, 0); lock_meta(L);
    lua_pushboolean(L, 0); lock_meta(L);
    lua_pushnil(L); lock_meta(L);
    lua_pushcfunction(L, l_no); lock_meta(L);
    return 0;
}
static void on_tick(lua_State *L, lua_Debug *ar) {
    (void)ar;
    if (!lua_isfinalizing(L)) cur->killed = ask(LOOK);
    if (!cur->killed) return;
    /* pcall must not save it: every line fails from here. Each coroutine has a hook of its own. */
    lua_sethook(L, on_tick, LUA_MASKLINE, 0);
    fail(L, cur->killed == 2 ? "FUNCTION LOAD timeout" : "Script killed by user with SCRIPT KILL...");
}
/* For code in C that can take long, where the hook does not run. The debugger looks between lines only. */
void bcache_look(lua_State *L) { if (L->allowhook && lua_gethook(L) == on_tick) on_tick(L, NULL); }
/* Which names a library finds. */
static void names(lua_State *L, const char *which) {
    lua_getmetatable(L, LUA_GLOBALSINDEX);
    lua_enablereadonlytable(L, -1, 0);
    lua_getfield(L, LUA_REGISTRYINDEX, which); lua_setfield(L, -2, "__index");
    lua_enablereadonlytable(L, -1, 1);
    lua_pop(L, 1);
}

static int start_ref;
/* An engine with newproxy collects garbage only while a script runs, where an error of a finalizer is caught. */
static int guarded(Engine *e, int args, int results, int handler) {
    if (e->old) lua_gc(e->L, LUA_GCRESTART, 0);
    int err = lua_pcall(e->L, args, results, handler);
    if (e->old) lua_gc(e->L, LUA_GCSTOP, 0);
    return err;
}
/* The first function on the script's stack. */
static void begin(void) {
    Engine *e = cur; lua_State *L = e->L; int err, base = lua_gettop(L);
    if (e->debug) lua_sethook(L, on_line, LUA_MASKLINE|LUA_MASKCOUNT, TICK); else lua_sethook(L, on_tick, LUA_MASKCOUNT, TICK);
    lua_pushcfunction(L, on_error);
    lua_rawgeti(L, LUA_REGISTRYINDEX, start_ref);
    if (e->loading) {
        names(L, "bcache.loading");
        err = guarded(e, 0, 0, 0);
        names(L, "bcache.running");
    } else {
        for (int i = 0; i < 2; i++) {
            lua_rawgeti(L, LUA_REGISTRYINDEX, e->refs[i]);
            luaL_unref(L, LUA_REGISTRYINDEX, e->refs[i]);
            e->refs[i] = LUA_NOREF;
        }
        if (e->number[1] == EVAL) {
            lua_enablereadonlytable(L, LUA_GLOBALSINDEX, 0);
            /* setfenv can put a table with a metatable here, which must have no say. */
            lua_pushliteral(L, "ARGV"); lua_insert(L, -2); lua_rawset(L, LUA_GLOBALSINDEX);
            lua_pushliteral(L, "KEYS"); lua_insert(L, -2); lua_rawset(L, LUA_GLOBALSINDEX);
            lua_enablereadonlytable(L, LUA_GLOBALSINDEX, 1);
            err = guarded(e, 0, 1, base+1);
        } else err = guarded(e, 2, 1, base+1);
    }
    lua_sethook(L, NULL, 0, 0);
    clear(e);
    if (err) {
        Text *t = &e->out;
        if (lua_istable(L, -1)) {
            /* No pcall holds from here on, so a metatable must have no say in these. */
            int at = lua_gettop(L);
            static const char *const parts[] = {"err", "source", "line"};
            for (int i = 0; i < 3; i++) { lua_pushstring(L, parts[i]); lua_rawget(L, at); }
            const char *p = lua_isstring(L, -3) ? lua_tostring(L, -3) : "ERR unknown error";
            if (e->loading) { say(t, "Error registering functions: "); say(t, p); }
            else {
                say(t, "-"); say_line(t, p, strlen(p));
                if (lua_isstring(L, -1) && lua_isstring(L, -2)) {
                    say(t, " script: "); say(t, e->name); say(t, ", on "); say_line(t, lua_tostring(L, -2), strlen(lua_tostring(L, -2)));
                    say(t, ":"); say_line(t, lua_tostring(L, -1), strlen(lua_tostring(L, -1))); say(t, ".");
                }
                say(t, "\r\n");
            }
        } else {
            const char *p = lua_isstring(L, -1) ? lua_tostring(L, -1) : "execution failure";
            if (e->loading) { say(t, "Error registering functions: ERR "); say(t, p); }
            else {
                size_t n = strlen(p); if (n > 100) n = 100;
                say(t, "-ERR Error running script "); say(t, e->name); say(t, ", ");
                say_line(t, p, n); say(t, "\r\n");
            }
        }
    } else if (!e->loading) {
        /* Making numbers uses out, so the reply grows elsewhere. */
        Text t = {0};
        write_value(e, L, &t);
        free(e->out.p); e->out = t;
    }
    lua_settop(L, base);
    e->loading = 0;
    e->number[0] = err;
    ask(DONE);
}

/* ---- what the server calls */

int32_t bc_lua_open(int32_t kind, int32_t old) {
    int i = 0;
    if (!stack) {
        size_t page = (size_t)sysconf(_SC_PAGESIZE);
        stack = mmap(NULL, STACK+page, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANON, -1, 0);
        if (stack == MAP_FAILED) { stack = NULL; return -1; }
        mprotect(stack, page, PROT_NONE); /* running over ends the program, not other data */
        stack += page;
    }
    while (i < engine_count && engines[i]) i++;
    if (i == engine_count) { engines = grown(engines, sizeof(Engine *)*(size_t)(i+1)); engines[engine_count++] = NULL; }
    Engine *e = calloc(1, sizeof(Engine));
    if (!e) return -1;
    e->refs[0] = e->refs[1] = LUA_NOREF;
    e->L = lua_newstate(more, e);
    if (!e->L) { free(e); return -1; }
    lua_pushcfunction(e->L, furnish); lua_pushinteger(e->L, kind); lua_pushinteger(e->L, old);
    if (lua_pcall(e->L, 2, 0, 0)) { lua_close(e->L); free(e); return -1; }
    if (old) lua_gc(e->L, LUA_GCSTOP, 0);
    e->old = old;
    engines[i] = e;
    return i;
}
void bc_lua_close(int32_t id) {
    Engine *e = engines[id], *was = cur;
    cur = e;
    lua_close(e->L);
    cur = was == e ? NULL : was;
    free(e->out.p); free(e->ends); free(e);
    engines[id] = NULL;
}
/* A number for the compiled code, or -1 when the text is an error. */
int32_t bc_lua_compile(int32_t id, const char *p, size_t n, int32_t kind) {
    Engine *e = engines[id];
    clear(e);
    /* A function may have put another table here with setfenv. */
    if (e->old && kind == LIBRARY) { lua_getfield(e->L, LUA_REGISTRYINDEX, "bcache.globals"); lua_replace(e->L, LUA_GLOBALSINDEX); }
    if (luaL_loadbuffer(e->L, p, n, kind == EVAL ? "@user_script" : "@user_function")) {
        size_t len; const char *w = lua_tolstring(e->L, -1, &len);
        if (w) add(&e->out, w, len);
        lua_pop(e->L, 1);
        return -1;
    }
    return luaL_ref(e->L, LUA_REGISTRYINDEX);
}
void bc_lua_forget(int32_t id, int32_t ref) { luaL_unref(engines[id]->L, LUA_REGISTRYINDEX, ref); }
/* Adds a key (0) or an argument (1) for the next start. */
void bc_lua_word(int32_t id, int32_t which, const char *p, size_t n) {
    Engine *e = engines[id]; lua_State *L = e->L;
    if (e->refs[which] == LUA_NOREF) { lua_newtable(L); e->refs[which] = luaL_ref(L, LUA_REGISTRYINDEX); e->counts[which] = 0; }
    lua_rawgeti(L, LUA_REGISTRYINDEX, e->refs[which]);
    lua_pushlstring(L, p, n);
    lua_rawseti(L, -2, ++e->counts[which]);
    lua_pop(L, 1);
}
/* Runs compiled code until it wants something. kind: a script, or a function of a library. */
int32_t bc_lua_start(int32_t id, int32_t ref, int32_t kind, int32_t loading, int32_t proto, const char *name, size_t n) {
    Engine *e = engines[id];
    for (int i = 0; i < 2; i++) if (e->refs[i] == LUA_NOREF) { lua_newtable(e->L); e->refs[i] = luaL_ref(e->L, LUA_REGISTRYINDEX); e->counts[i] = 0; }
    if (n > sizeof e->name-1) n = sizeof e->name-1;
    if (n) memcpy(e->name, name, n);
    e->name[n] = 0;
    e->killed = 0; e->loading = loading; e->proto = proto; e->script_proto = 2; e->number[1] = kind;
    cur = e; start_ref = ref;
    prepare();
    return go();
}
int32_t bc_lua_resume(int32_t id, int32_t code, const char *p, size_t n) {
    cur = engines[id];
    cur->code = code; cur->answer = p; cur->answer_len = n;
    return go();
}
/* Whether a debugger looks on from the next start. */
void bc_lua_debug(int32_t id, int32_t on) { engines[id]->debug = on; engines[id]->pause = 0; }
/* A debugger's connection, which is read and written while everything else waits. */
int64_t bc_lua_tell(int32_t fd, const char *p, size_t n) {
    while (n) {
        ssize_t did = write(fd, p, n);
        if (did > 0) { p += did; n -= (size_t)did; continue; }
        if (did < 0 && errno == EINTR) continue;
        if (did < 0 && errno != EAGAIN) return -1;
        struct pollfd wait = {fd, POLLOUT, 0};
        if (poll(&wait, 1, 5000) == 0) return -1;
    }
    return 0;
}
int64_t bc_lua_hear(int32_t fd, char *p, size_t n) {
    for (;;) {
        ssize_t did = read(fd, p, n);
        if (did >= 0 || (errno != EINTR && errno != EAGAIN)) return did;
        struct pollfd wait = {fd, POLLIN, 0};
        poll(&wait, 1, -1);
    }
}
uint64_t bc_lua_size(int32_t id) { return engines[id]->out.n; }
uint64_t bc_lua_words(int32_t id) { return engines[id]->words; }
void bc_lua_take(int32_t id, char *p, size_t n, uint64_t *ends, size_t m) {
    Engine *e = engines[id];
    if (n) memcpy(p, e->out.p, n);
    if (m) memcpy(ends, e->ends, m*sizeof(uint64_t));
}
int64_t bc_lua_number(int32_t id, int32_t which) { return engines[id]->number[which]; }
uint64_t bc_lua_bits(int32_t id, int32_t which) { return (uint64_t)engines[id]->number[which]; }
uint64_t bc_lua_memory(int32_t id) { return engines[id]->used; }
/* Called after each script. Collects garbage after every 50th. */
void bc_lua_tidy(int32_t id) {
    static int runs;
    Engine *e = engines[id];
    /* One large reply must not hold its memory for good. */
    if (e->out.room > 1<<20) { free(e->out.p); e->out = (Text){0}; }
    if (!e->old && ++runs == 50) { runs = 0; lua_gc(engines[id]->L, LUA_GCSTEP, 50); }
}
/* locale-collate: how texts are put in order, by SORT with ALPHA and by scripts. 0: the system has no such order.
 * 1: by their bytes. 2: in another way. */
int32_t bc_lua_locale(const uint8_t *p, size_t n) {
    char name[256];
    if (n >= sizeof name) return 0;
    memcpy(name, p, n); name[n] = 0;
    const char *now = setlocale(LC_COLLATE, name);
    return !now ? 0 : !strcmp(now, "C") || !strcmp(now, "POSIX") ? 1 : 2;
}
/* Two texts, each with a zero after it that its length does not count. */
int32_t bc_lua_collate(const char *a, size_t n, const char *b, size_t m) { (void)n; (void)m; return strcoll(a, b); }
/* SHA-1, as FIPS 180-4 describes it, of a script: its name. As 40 digits. */
void bc_lua_sha1(const uint8_t *p, size_t n, char *name, size_t room) {
    uint32_t h[5] = {0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0}, w[80];
    uint8_t end[128] = {0};
    size_t whole = n/64*64, rest = n-whole, last = rest < 56 ? 64 : 128;
    if (room < 40) return;
    if (rest) memcpy(end, p+whole, rest);
    end[rest] = 0x80;
    for (int i = 0; i < 8; i++) end[last-1-i] = (uint8_t)((uint64_t)n*8 >> 8*i);
    for (size_t at = 0; at < whole+last; at += 64) {
        const uint8_t *b = at < whole ? p+at : end+(at-whole);
        uint32_t a = h[0], c = h[2], d = h[3], e = h[4], f = h[1];
        for (int i = 0; i < 16; i++) w[i] = (uint32_t)b[4*i]<<24 | (uint32_t)b[4*i+1]<<16 | (uint32_t)b[4*i+2]<<8 | b[4*i+3];
        for (int i = 16; i < 80; i++) { uint32_t x = w[i-3]^w[i-8]^w[i-14]^w[i-16]; w[i] = x<<1 | x>>31; }
        for (int i = 0; i < 80; i++) {
            uint32_t x = i < 20 ? ((f&c)|(~f&d))+0x5a827999 : i < 40 ? (f^c^d)+0x6ed9eba1 : i < 60 ? ((f&c)|(f&d)|(c&d))+0x8f1bbcdc : (f^c^d)+0xca62c1d6;
            x += (a<<5 | a>>27)+e+w[i];
            e = d; d = c; c = f<<30 | f>>2; f = a; a = x;
        }
        h[0] += a; h[1] += f; h[2] += c; h[3] += d; h[4] += e;
    }
    for (int i = 0; i < 40; i++) name[i] = "0123456789abcdef"[h[i/8] >> (28-i%8*4) & 15];
}

#ifdef __APPLE__
/* On macOS a large block that grew in place leaves memory behind when it is freed. All of this program, the runtime of Blood
   too, grows its blocks here: large ones move, and the system does the rest. */
#include <dlfcn.h>
#include <mach/mach.h>
#include <malloc/malloc.h>
void *realloc(void *p, size_t n) {
    static void *(*own)(void *, size_t);
    vm_address_t old = (vm_address_t)p;
    size_t had;
    void *q;
    if (!own) own = (void *(*)(void *, size_t))dlsym(RTLD_NEXT, "realloc");
    if (n < 1024*1024 || !p) return own(p, n);
    had = malloc_size(p);
    if (had < 1024*1024 || n <= had) return own(p, n);
    q = malloc(n);
    if (!q) return 0;
    if ((old | (uintptr_t)q | had) % vm_page_size || vm_copy(mach_task_self(), old, had, (vm_address_t)q)) memcpy(q, p, had);
    /* The system keeps freed blocks with all they held, so new pages take the place of the old ones first. */
    else vm_allocate(mach_task_self(), &old, had, VM_FLAGS_FIXED|VM_FLAGS_OVERWRITE|VM_MAKE_TAG(VM_MEMORY_MALLOC_LARGE));
    free(p);
    return q;
}
#endif
