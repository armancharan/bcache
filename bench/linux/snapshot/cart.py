"""Django's cache-only session backend, using disposable loopback databases."""
from importlib.metadata import version
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import django
from django.conf import settings
from django.http import JsonResponse
from django.test import Client, override_settings
from django.urls import path

import snapshot as s

if not __debug__:
    raise RuntimeError("assertions required")

settings.configure(
    SECRET_KEY=secrets.token_hex(32),
    ROOT_URLCONF=__name__,
    SESSION_ENGINE="django.contrib.sessions.backends.cache",
    MIDDLEWARE=["django.contrib.sessions.middleware.SessionMiddleware"],
    ALLOWED_HOSTS=["testserver"],
    SESSION_COOKIE_AGE=3600,
)
django.setup()


def cart(request):
    session = request.session
    if request.method == "POST":
        action = request.POST["action"]
        if action == "add":
            session["items"] = session.get("items", 0) + 1
        elif action == "rotate":
            session.cycle_key()
        elif action == "logout":
            session.flush()
        elif action == "short":
            session["items"] = 3
            session.set_expiry(2)
        else:
            raise ValueError(action)
    return JsonResponse({"items": session.get("items", 0)})


urlpatterns = [path("cart/", cart)]


def check(user, count, action=None):
    reply = user.post("/cart/", {"action": action}) if action else user.get("/cart/")
    assert reply.status_code == 200 and reply.json() == {"items": count}


def replay(cookie, count):
    user = Client()
    user.cookies[settings.SESSION_COOKIE_NAME] = cookie
    check(user, count)


def cookie(user):
    return user.cookies[settings.SESSION_COOKIE_NAME].value


def trial(writer):
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        user, other = Client(), Client()
        for stage, binary in enumerate((s.REDIS, writer, s.REDIS)):
            with s.running(binary, folder) as server:
                port = server.connection_pool.connection_kwargs["port"]
                config = {"BACKEND": "django.core.cache.backends.redis.RedisCache",
                          "LOCATION": f"redis://127.0.0.1:{port}/0"}
                with override_settings(CACHES={"default": config}):
                    if stage == 0:
                        check(user, 1, "add")
                        check(other, 1, "add")
                        old = cookie(user)
                        assert cookie(other) != old and server.dbsize() == 2
                        assert server.save()
                    elif stage == 1:
                        check(user, 1)
                        check(user, 2, "add")
                        check(user, 2, "rotate")
                        current = cookie(user)
                        assert current != old
                        replay(old, 0)
                        replay(current, 2)
                        check(other, 1)
                        logged_out = cookie(other)
                        check(other, 0, "logout")
                        replay(logged_out, 0)
                        short = Client()
                        check(short, 3, "short")
                        replay(cookie(short), 3)
                        until = monotonic() + 6
                        while server.dbsize() != 1 and monotonic() < until:
                            sleep(.05)
                        replay(cookie(short), 0)
                        assert server.dbsize() == 1
                        key, = server.keys("*")
                        expiry = server.pexpiretime(key)
                        assert 0 < server.pttl(key) <= 3600000
                        assert server.save()
                    else:
                        assert server.dbsize() == 1 and server.pexpiretime(key) == expiry
                        replay(current, 2)
                        replay(logged_out, 0)
                        replay(old, 0)
                        replay(cookie(short), 0)
                        check(user, 0, "logout")
                        replay(current, 0)
                        assert server.dbsize() == 0
        print("cart round trip OK", Path(writer).name, flush=True)


if __name__ == "__main__":
    print("Django", version("Django"), "redis-py", version("redis"), flush=True)
    for writer in (s.REDIS, s.CANDIDATE):
        trial(writer)
