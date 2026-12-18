"""تست‌های ماژول ``modules/soroush_health`` و مسیرِ قطعیِ نشستِ باطل.

پوشش می‌دهد (مطابقِ الزامِ رفع باگِ ``ModuleNotFoundError``):

* وجود و صحتِ هشت نمادِ واردشده در ``core/bot_working_split_ok.py``،
* تشخیصِ *دائم* بودن خطای احراز هویت (بدونِ حلقهٔ reconnect بی‌نهایت)،
* ``connect_identified`` (تلاشِ محدود، ``FatalAuthError`` برای خطای دائم،
  ``IdentityUnavailable`` برای نبودِ شناسه)،
* ``install_dispatch_observer`` (بی‌خطر، تکرارِ نصب بی‌اثر)،
* ``ReceiveStatus`` / ``safe_error`` / ``self_id``،
* ثبتِ ``fatal_error`` در ناظرِ اتصال و توقفِ بازسازی پس از آن،
* استقلالِ نشست: ردِ نشستِ بیگانه برای instance دیگر و اولویتِ
  ``SOROUSH_SESSION_STRING_FOXORA2``.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

import core.bot_working_split_ok as core  # noqa: E402
import modules.connection_guard as connection_guard  # noqa: E402
from modules.soroush_health import (  # noqa: E402
    FatalAuthError,
    IdentityCheckUnavailable,
    IdentityUnavailable,
    ReceiveStatus,
    connect_identified,
    install_dispatch_observer,
    is_permanent_auth_error,
    loop_problem,
    safe_error,
    self_id,
)


# ---------------------------------------------------------------------------
#  ابزارهای قلابی
# ---------------------------------------------------------------------------
class AuthKeyUnregisteredError(Exception):
    """قلابی با دقیقاً همان نامِ کلاسِ SPlusthon."""


class TransientNetworkError(Exception):
    pass


class RecordingLogger:
    def __init__(self):
        self.info = []
        self.errors = []

    def log_info(self, message):
        self.info.append(message)

    def log_error(self, message):
        self.errors.append(message)


class FakeClient:
    """کلاینت قلابی برای ``connect_identified``."""

    def __init__(self, me=None, connect_error=None, get_me_script=()):
        self.me = me
        self.connect_error = connect_error
        self.get_me_script = list(get_me_script)
        self.connects = 0
        self.get_me_calls = 0
        self.disconnects = 0
        self.connected = False
        self._self_id = None

    async def connect(self):
        self.connects += 1
        if self.connect_error is not None:
            raise self.connect_error
        self.connected = True

    async def disconnect(self):
        self.disconnects += 1
        self.connected = False

    async def get_me(self):
        self.get_me_calls += 1
        if self.get_me_script:
            item = self.get_me_script.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return self.me

    def is_connected(self):
        return self.connected


class FakeWireClient(FakeClient):
    """کلاینت قلابی با ساختارِ dispatch واقعی‌تر برای ``_rebuild_client``."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._event_builders = []

    async def _dispatch_update(self, update):
        return f"dispatched:{type(update).__name__}"


def make_bot() -> core.SoroushAntiSpamBot:
    bot = core.SoroushAntiSpamBot.__new__(core.SoroushAntiSpamBot)
    bot.logger = RecordingLogger()
    bot.config_manager = SimpleNamespace(
        get=lambda _key, default=None: default
    )
    bot.reply_input_peer_cache = {}
    bot.bot_account_id = None
    bot.connection_supervisor = SimpleNamespace(
        note_rpc_timeout=lambda *a, **k: None
    )
    return bot


def make_session_string(dc_id=1, address="1.2.3.4", port=443) -> str:
    """یک رشتهٔ نشستِ *معتبر* (base64/struct) برای تست‌های ایزولاسیون."""
    from splusthon.crypto import AuthKey
    from splusthon.sessions import StringSession

    session = StringSession()
    session.auth_key = AuthKey(os.urandom(256))
    session.set_dc(dc_id, address, port)
    encoded = session.save()
    assert encoded
    return encoded


# ---------------------------------------------------------------------------
#  ۱) ایمپورتِ سالمِ core و نمادهای هشت‌گانه
# ---------------------------------------------------------------------------
def test_core_imports_all_health_symbols():
    for name in (
        "FatalAuthError",
        "IdentityUnavailable",
        "ReceiveStatus",
        "connect_identified",
        "is_permanent_auth_error",
        "safe_error",
        "self_id",
        "install_dispatch_observer",
    ):
        assert hasattr(core, name), f"core.{name} missing"
    assert core.FatalAuthError is FatalAuthError
    assert issubclass(FatalAuthError, RuntimeError)
    # خروجِ تمیز: IdentityUnavailable باید همان مسیرِ کد ۴۳ را طی کند.
    assert issubclass(IdentityUnavailable, FatalAuthError)


# ---------------------------------------------------------------------------
#  ۲) تشخیصِ خطای دائم
# ---------------------------------------------------------------------------
def test_permanent_auth_error_detection():
    err = AuthKeyUnregisteredError(
        "The key is not registered in the system (caused by GetStateRequest)"
    )
    assert is_permanent_auth_error(err) is True
    assert is_permanent_auth_error(
        RuntimeError("RPCError 401: AUTH_KEY_UNREGISTERED")
    ) is True
    assert is_permanent_auth_error(TransientNetworkError("timeout")) is False
    assert is_permanent_auth_error(ConnectionResetError("eof")) is False
    assert is_permanent_auth_error(None) is False


def test_permanent_auth_error_covers_our_own_errors():
    # بدون این، FatalAuthError در مسیر rebuild «خطای موقت» تلقی می‌شد و
    # حلقهٔ اتصالِ بی‌نهایت می‌ساخت.
    assert is_permanent_auth_error(FatalAuthError("x")) is True
    assert is_permanent_auth_error(IdentityUnavailable("x")) is True

    class UnauthorizedError(Exception):
        pass

    class SessionPasswordNeededError(UnauthorizedError):
        pass

    # زیرکلاس‌های UnauthorizedError در SPlusthon هم دائم‌اند.
    assert is_permanent_auth_error(SessionPasswordNeededError("2fa")) is True


def test_permanent_auth_error_never_raises():
    class Broken:
        def __str__(self):
            raise ValueError("boom")

    assert is_permanent_auth_error(Broken()) is False


# ---------------------------------------------------------------------------
#  ۳) safe_error / self_id
# ---------------------------------------------------------------------------
def test_safe_error_is_single_line_bounded_and_redacted():
    secret = "A" * 80
    text = safe_error(RuntimeError(f"bad session\n{secret}   more"), limit=120)
    assert "\n" not in text
    assert text.startswith("RuntimeError:")
    assert secret not in text
    assert "[redacted]" in text
    assert len(text) <= 121
    assert safe_error(None) == "unknown error"
    assert safe_error(ValueError()) == "ValueError"


def test_self_id_accepts_every_shape():
    assert self_id(None) is None
    assert self_id(77) == 77
    assert self_id(SimpleNamespace(id=42)) == 42
    assert self_id({"id": 44}) == 44
    assert self_id({"user_id": "45"}) == 45
    assert self_id(SimpleNamespace(user_id=43)) == 43
    assert self_id(SimpleNamespace(id=None)) is None
    assert self_id(SimpleNamespace(id="abc")) is None
    assert self_id(SimpleNamespace()) is None
    assert self_id(True) is None


# ---------------------------------------------------------------------------
#  ۴) ReceiveStatus
# ---------------------------------------------------------------------------
def test_receive_status_logs_first_and_then_periodically():
    status = ReceiveStatus(log_every=3)
    assert status.received == 0
    flags = [status.note() for _ in range(7)]
    # لاگِ اولین پیام (اثباتِ زنده‌بودنِ حلقهٔ دریافت) و بعد هر ۳ پیام.
    assert flags == [True, False, True, False, False, True, False]
    assert status.received == 7
    assert status.idle_for() is not None
    status.reset()
    assert status.received == 0
    assert status.idle_for() is None
    assert status.note() is True


def test_receive_status_note_never_raises():
    status = ReceiveStatus(log_every=-5)  # مقدارِ نامعتبر نباید بشکند
    assert status.note() is True
    assert status.note() is False


# ---------------------------------------------------------------------------
#  ۵) connect_identified
# ---------------------------------------------------------------------------
def test_connect_identified_happy_path():
    async def scenario():
        client = FakeClient(me=SimpleNamespace(id=9001))
        me = await connect_identified(client, backoff=(0.0,))
        return client, me

    client, me = asyncio.run(scenario())
    assert me.id == 9001
    assert client.connects == 1
    assert client.get_me_calls == 1
    assert client._self_id == 9001  # هویت برای کلاینت هم ذخیره شد


def test_connect_identified_unauthorized_session_is_fatal_without_retry():
    async def scenario():
        client = FakeClient(me=None)  # SPlusthon روی Unauthorized None می‌دهد
        with pytest.raises(FatalAuthError):
            await connect_identified(client, backoff=(0.0,))
        return client

    client = asyncio.run(scenario())
    assert client.get_me_calls == 1  # هیچ retry روی نشستِ باطل


def test_connect_identified_permanent_rpc_error_is_fatal_without_retry():
    async def scenario():
        client = FakeClient(
            get_me_script=[AuthKeyUnregisteredError("not registered")]
        )
        with pytest.raises(FatalAuthError):
            await connect_identified(client, backoff=(0.0,))
        return client

    client = asyncio.run(scenario())
    assert client.get_me_calls == 1


def test_connect_identified_transient_error_is_retried_then_propagated():
    async def scenario():
        client = FakeClient(
            get_me_script=[
                TransientNetworkError("reset"),
                TransientNetworkError("reset"),
                SimpleNamespace(id=5),
            ]
        )
        me = await connect_identified(client, backoff=(0.0, 0.0, 0.0))
        return client, me

    client, me = asyncio.run(scenario())
    assert client.get_me_calls == 3
    assert me.id == 5


def test_connect_identified_missing_identity_is_fatal():
    async def scenario():
        # وصل است ولی هیچ شناسه‌ای ندارد: نباید dispatcherِ بی‌هویت بالا برود.
        client = FakeClient(me=SimpleNamespace(username="ghost"))
        with pytest.raises(IdentityUnavailable):
            await connect_identified(client, backoff=(0.0,))

    asyncio.run(scenario())


def test_connect_identified_missing_client_is_identity_unavailable():
    with pytest.raises(IdentityUnavailable):
        asyncio.run(connect_identified(None))


def test_connect_identified_connect_error_permanent_is_fatal():
    async def scenario():
        client = FakeClient(connect_error=AuthKeyUnregisteredError("gone"))
        with pytest.raises(FatalAuthError):
            await connect_identified(client, backoff=(0.0,))
        return client

    client = asyncio.run(scenario())
    assert client.get_me_calls == 0


def test_connect_identified_connect_transient_then_success():
    async def scenario():
        client = FakeClient(me=SimpleNamespace(id=8))
        attempts = {"n": 0}

        async def connect_once():
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise TransientNetworkError("refused")
            await FakeClient.connect(client)

        client.connect = connect_once
        me = await connect_identified(client, backoff=(0.0, 0.0, 0.0))
        return client, me, attempts["n"]

    client, me, attempts = asyncio.run(scenario())
    assert me.id == 8
    assert attempts == 2      # یک خطای موقت، بعد موفقیت — نه حلقهٔ بی‌نهایت
    assert client.connects == 1


def test_connect_identified_bounds_connect_and_cleans_partial_client():
    class HangingConnect(FakeClient):
        async def connect(self):
            self.connects += 1
            await asyncio.sleep(3600)

    async def scenario():
        client = HangingConnect(me=SimpleNamespace(id=1))
        with pytest.raises(TimeoutError):
            await connect_identified(
                client, attempts=1, backoff=(0.0,), connect_timeout=0.02
            )
        return client

    client = asyncio.run(scenario())
    assert client.connects == 1
    assert client.disconnects == 1


def test_connect_identified_bounds_identity_rpc_and_cleans_client():
    class HangingIdentity(FakeClient):
        async def get_me(self):
            self.get_me_calls += 1
            await asyncio.sleep(3600)

    async def scenario():
        client = HangingIdentity()
        with pytest.raises(IdentityCheckUnavailable):
            await connect_identified(
                client, attempts=1, backoff=(0.0,), identity_timeout=0.02
            )
        return client

    client = asyncio.run(scenario())
    assert client.get_me_calls == 1
    assert client.disconnects == 1


def test_connect_identified_rejects_dead_soroush_update_loop():
    class Handle:
        def __init__(self, finished):
            self.finished = finished

        def done(self):
            return self.finished

    async def scenario():
        client = FakeClient(me=SimpleNamespace(id=8))
        client._updates_handle = Handle(True)
        client._keepalive_handle = Handle(False)
        with pytest.raises(IdentityCheckUnavailable, match="update dispatch"):
            await connect_identified(client, attempts=1, backoff=(0.0,))
        return client

    client = asyncio.run(scenario())
    assert client.disconnects == 1
    assert loop_problem(client) == "update dispatch loop not running"


# ---------------------------------------------------------------------------
#  ۶) install_dispatch_observer
# ---------------------------------------------------------------------------
def test_dispatch_observer_counts_and_logs_first_update():
    logger = RecordingLogger()

    async def scenario():
        client = FakeWireClient(me=SimpleNamespace(id=1))
        observer = install_dispatch_observer(client, logger, log_every=2)
        results = [
            await client._dispatch_update(SimpleNamespace())
            for _ in range(3)
        ]
        # نصبِ دوباره نباید دو لایه بسازد.
        again = install_dispatch_observer(client, logger, log_every=2)
        results.append(await client._dispatch_update(SimpleNamespace()))
        return client, observer, again, results

    client, observer, again, results = asyncio.run(scenario())
    assert observer is again
    assert observer.count == 4
    assert results[0] == "dispatched:SimpleNamespace"  # رفتارِ اصلی دست‌نخورده
    # اولین پیام + هر log_every پیام (اینجا ۱، ۲ و ۴)؛ نه هر پیام.
    dispatch_logs = [line for line in logger.info if "SPLUS DISPATCH" in line]
    assert len(dispatch_logs) == 3
    assert "count=1" in dispatch_logs[0]
    assert client._soroush_health_dispatch_observer is observer


def test_dispatch_observer_is_noop_without_dispatch_methods():
    logger = RecordingLogger()

    class Bare:
        pass

    assert install_dispatch_observer(Bare(), logger) is None
    assert install_dispatch_observer(None, logger) is None


def test_dispatch_observer_does_not_swallow_original_errors():
    logger = RecordingLogger()

    class Exploding:
        async def _dispatch_update(self, update):
            raise ValueError("handler exploded")

    client = Exploding()
    install_dispatch_observer(client, logger)
    with pytest.raises(ValueError):
        asyncio.run(client._dispatch_update(object()))


def test_dispatch_observer_records_and_marks_permanent_auth_failure():
    class Unauthorized:
        async def _dispatch_update(self, update):
            raise AuthKeyUnregisteredError("not registered")

    client = Unauthorized()
    observer = install_dispatch_observer(client, RecordingLogger())
    with pytest.raises(AuthKeyUnregisteredError):
        asyncio.run(client._dispatch_update(object()))

    assert client._foxora_dispatch_failures == 1
    assert observer.failures == 1
    assert is_permanent_auth_error(client._foxora_dispatch_auth_error)

    supervisor = connection_guard.ConnectionSupervisor(client)
    with pytest.raises(FatalAuthError):
        supervisor.diagnose()
    assert supervisor.fatal_error is not None


# ---------------------------------------------------------------------------
#  ۷) ناظرِ اتصال: ثبتِ خطاِ دائم و توقفِ بازسازی
# ---------------------------------------------------------------------------
def test_supervisor_records_fatal_error_and_stops_rebuilding():
    logger = RecordingLogger()

    async def scenario():
        client = FakeClient(me=SimpleNamespace(id=1))
        calls = {"factory": 0}

        async def factory(old, reason):
            calls["factory"] += 1
            raise FatalAuthError("AuthKeyUnregisteredError: session dead")

        supervisor = connection_guard.ConnectionSupervisor(
            client, logger=logger, client_factory=factory
        )
        with pytest.raises(FatalAuthError):
            await supervisor.rebuild("unit-test")

        # بعد از ثبتِ خطا، حلقهٔ ناظر نباید هیچ بازسازی‌ای انجام دهد.
        supervisor.check_interval = 0.001
        await asyncio.wait_for(supervisor.run(sleep=asyncio.sleep), timeout=5)
        return supervisor, calls, client

    supervisor, calls, client = asyncio.run(scenario())
    assert supervisor.fatal_error is not None
    assert calls["factory"] == 1  # فقط همان یک تلاشِ قبل از ثبتِ خطا
    assert client.disconnects >= 1  # کلاینتِ غیرقابل‌اعتماد قطع شد
    assert any("FATAL SESSION" in line for line in logger.errors)


def test_supervisor_ignores_transient_errors_in_factory():
    async def scenario():
        client = FakeClient(me=SimpleNamespace(id=1))

        async def factory(old, reason):
            raise ConnectionError("network down")

        supervisor = connection_guard.ConnectionSupervisor(
            client, logger=RecordingLogger(), client_factory=factory
        )
        with pytest.raises(ConnectionError):
            await supervisor.rebuild("unit-test")
        return supervisor

    supervisor = asyncio.run(scenario())
    # خطای موقت نباید دائمی ثبت شود (وگرنه reconnectِ سالم متوقف می‌شد).
    assert supervisor.fatal_error is None


def test_supervisor_run_returns_when_fatal_pre_recorded():
    async def scenario():
        client = FakeClient(me=SimpleNamespace(id=1))
        calls = {"factory": 0}

        async def factory(old, reason):
            calls["factory"] += 1
            raise FatalAuthError("dead")

        supervisor = connection_guard.ConnectionSupervisor(
            client,
            logger=RecordingLogger(),
            client_factory=factory,
            check_interval=0.001,
        )
        supervisor.fatal_error = FatalAuthError("already dead")
        await asyncio.wait_for(supervisor.run(sleep=asyncio.sleep), timeout=5)
        return calls["factory"]

    assert asyncio.run(scenario()) == 0


# ---------------------------------------------------------------------------
#  ۸) مسیرِ واقعیِ core: rebuild و connect تأییدشده
# ---------------------------------------------------------------------------
def test_rebuild_client_turns_permanent_auth_error_into_fatal(monkeypatch):
    bot = make_bot()
    old_client = FakeWireClient(me=SimpleNamespace(id=1))
    new_client = FakeWireClient(me=SimpleNamespace(id=1))
    bot.client = old_client
    bot._make_client = lambda: new_client

    async def fatal_connect(client):
        raise FatalAuthError("AuthKeyUnregisteredError: session dead")

    monkeypatch.setattr(core, "install_self_admin_shield", lambda *a, **k: None)
    monkeypatch.setattr(core, "instrument_client", lambda *a, **k: None)
    monkeypatch.setattr(
        core.connection_guard, "install_rpc_timeout", lambda *a, **k: None
    )
    monkeypatch.setattr(core, "connect_identified", fatal_connect)

    with pytest.raises(FatalAuthError):
        asyncio.run(bot._rebuild_client(old_client, "unit-test"))

    # کاندیدِ شکست‌خورده بسته شد و کلاینتِ منتشرشده دست‌نخورده ماند:
    # نشست/وضعیتِ گروه‌ها هرگز ریست نمی‌شود.
    assert new_client.disconnects == 1
    assert bot.client is old_client


def test_rebuild_client_returns_none_on_transient_error(monkeypatch):
    bot = make_bot()
    old_client = FakeWireClient(me=SimpleNamespace(id=1))
    new_client = FakeWireClient(me=SimpleNamespace(id=1))
    bot.client = old_client
    bot._make_client = lambda: new_client

    async def flaky_connect(client):
        raise ConnectionError("temporary network problem")

    monkeypatch.setattr(core, "install_self_admin_shield", lambda *a, **k: None)
    monkeypatch.setattr(core, "instrument_client", lambda *a, **k: None)
    monkeypatch.setattr(
        core.connection_guard, "install_rpc_timeout", lambda *a, **k: None
    )
    monkeypatch.setattr(core, "connect_identified", flaky_connect)

    result = asyncio.run(bot._rebuild_client(old_client, "unit-test"))
    assert result is None
    assert bot.client is old_client
    assert any(
        "CLIENT REBUILD FAILED category=" in line for line in bot.logger.errors
    )


def test_connect_verified_client_records_identity(monkeypatch):
    bot = make_bot()
    client = FakeWireClient()
    saved = []

    async def fake_connect(client):
        return SimpleNamespace(id=4242)

    monkeypatch.setattr(core, "connect_identified", fake_connect)
    monkeypatch.setattr(core, "save_persisted_bot_id", saved.append)

    me = asyncio.run(bot._connect_verified_client(client))
    assert me.id == 4242
    assert bot.bot_account_id == 4242
    assert saved == [4242]
    assert any("identity=verified" in line for line in bot.logger.info)


def test_connect_verified_client_refuses_unidentified_session(monkeypatch):
    bot = make_bot()
    client = FakeWireClient()

    async def no_identity(client):
        raise IdentityUnavailable(
            "SOROUSH_SESSION_STRING_FOXORA is missing; refusing another "
            "instance's generic session"
        )

    monkeypatch.setattr(core, "connect_identified", no_identity)
    saved = []
    monkeypatch.setattr(core, "save_persisted_bot_id", saved.append)

    with pytest.raises(IdentityUnavailable):
        asyncio.run(bot._connect_verified_client(client))
    assert saved == []


# ---------------------------------------------------------------------------
#  ۹) استقلالِ نشست (Foxora2 در برابر Foxora / سایر ربات‌ها)
# ---------------------------------------------------------------------------
def test_make_client_refuses_foreign_session_for_foxora_instance(monkeypatch):
    bot = make_bot()
    monkeypatch.setenv("BOT_INSTANCE", "foxora")
    monkeypatch.delenv("SOROUSH_SESSION_STRING_FOXORA", raising=False)
    monkeypatch.setenv("SOROUSH_SESSION_STRING", "SOME_OTHER_BOTS_SESSION")

    with pytest.raises(IdentityUnavailable):
        bot._make_client()


def test_make_client_prefers_foxora2_specific_session(monkeypatch):
    own_session = make_session_string(dc_id=2, address="1.2.3.4", port=443)
    generic_session = make_session_string(dc_id=1, address="9.9.9.9", port=443)

    bot = make_bot()
    monkeypatch.setenv("BOT_INSTANCE", "foxora2")
    monkeypatch.setenv("SOROUSH_SESSION_STRING_FOXORA2", own_session)
    monkeypatch.setenv("SOROUSH_SESSION_STRING", generic_session)

    client = bot._make_client()
    assert client.session.save() == own_session


def test_make_client_never_reads_foxora1_session_for_foxora2(monkeypatch):
    foreign_session = make_session_string(dc_id=1, address="8.8.8.8", port=443)
    generic_session = make_session_string(dc_id=3, address="4.4.4.4", port=443)

    bot = make_bot()
    monkeypatch.setenv("BOT_INSTANCE", "foxora2")
    monkeypatch.setenv("SOROUSH_SESSION_STRING_FOXORA", foreign_session)
    monkeypatch.delenv("SOROUSH_SESSION_STRING_FOXORA2", raising=False)
    monkeypatch.setenv("SOROUSH_SESSION_STRING", generic_session)

    # نشستِ اختصاصی Foxora هرگز به Foxora2 نمی‌رسد؛ فقط generic fallback.
    client = bot._make_client()
    assert client.session.save() == generic_session


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
