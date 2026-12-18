"""سلامتِ نشست و هویتِ سروش برای Foxora2 — لایهٔ تشخیص خطای *دائم*.

این ماژول جایگزینِ پیاده‌سازی قبلیِ درون‌خطی در
``core/bot_working_split_ok.py`` (حذف‌شده در کامیت ``12e2c46``) است و فقط
روی «دائم بودنِ» خطا تصمیم می‌گیرد؛ هیچ‌گاه خودش reconnect نمی‌زند، نشستی
را نمی‌خواند/نمی‌نویسد و به متغیرهای محیطیِ ربات‌های دیگر دست نمی‌زند:

* ``FatalAuthError`` — نشست سروش باطل/منقضی است: توقفِ قطعی و فقط یک‌بار
  با کد خروجِ ۴۳ (``modules.watchdog_reporting.FATAL_AUTH_EXIT_CODE``) تا
  watchdog هیچ‌وقت پروسه را دوباره بالا نیاورد (بدون restart-loop و بدون
  طوفانِ reconnect).
* ``IdentityUnavailable`` — نشست/هویتِ اختصاصیِ همین instance در دسترس
  نیست؛ زیرِ‌کلاسِ ``FatalAuthError`` است تا همان مسیرِ خروجِ تمیز را طی
  کند و هرگز از نشستِ بیگانه (Foxora / B2 / generic) استفاده نشود.
* ``is_permanent_auth_error`` — تشخیصِ دفاعی *بدون* وابستگیِ سخت به
  SPlusthon: نامِ کلاس در زنجیرهٔ MRO + متنِ خطا (همان رفتارِ قبلی).
* ``safe_error`` — رشتهٔ تک‌خطی، کوتاه و بدونِ نشتِ نشست برای لاگ و پیامِ
  خروجِ ربات.
* ``connect_identified`` — اتصال + تأییدِ هویت با ``get_me`` و تلاشِ محدود؛
  خطای دائم → ``FatalAuthError``، نبودِ شناسه → ``IdentityUnavailable``.
* ``self_id`` — خواندنِ شناسهٔ حساب از هر شکلِ ممکنِ خروجیِ ``get_me``.
* ``ReceiveStatus`` — شمارندهٔ پیام‌هایی که به هندلرها می‌رسند (لاگِ اولین
  پیام و بعدِ هر N پیام؛ بدونِ طوفانِ لاگ).
* ``install_dispatch_observer`` — ناظرِ بی‌خطر روی ``_dispatch_update`` تا
  معلوم شود حلقهٔ دریافت واقعاً آپدیت‌ها را به لایهٔ هندلر می‌رساند.

پیام‌های کلیدی در لاگ:
``SPLUS CONNECTING/CONNECTED/RECOVERED identity=...``,
``SPLUS MESSAGE RECEIVED count=...``، ``SPLUS DISPATCH ...``.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import time
from typing import Any, Optional

__all__ = [
    "FatalAuthError",
    "IdentityCheckUnavailable",
    "IdentityUnavailable",
    "ReceiveStatus",
    "connect_identified",
    "identify_self",
    "loop_problem",
    "install_dispatch_observer",
    "is_permanent_auth_error",
    "safe_error",
    "self_id",
]

# ---------------------------------------------------------------------------
# تشخیص خطای دائم نشست
# ---------------------------------------------------------------------------
# نام‌های کلاس در SPlusthon (و هر کتابخانهٔ سازگار با همان نام). تشخیص از روی
# *نام* است نه import، چون: ۱) نبودِ کتابخانه نباید import ماژول را بشکند،
# ۲) تست‌ها کلاس‌های قلابی با همان نام می‌سازند، ۳) MRO همهٔ زیرکلاس‌ها را
# پوشش می‌دهد (مثلاً همهٔ خطاهای 401 از UnauthorizedError ارث می‌برند).
_PERMANENT_AUTH_NAMES = frozenset({
    "AuthKeyUnregisteredError",
    "AuthKeyInvalidError",
    "AuthKeyNotFound",
    "AuthKeyPermEmptyError",
    "AuthKeyDuplicatedError",
    "UserDeactivatedError",
    "UserDeactivatedBanError",
    "SessionRevokedError",
    "SessionExpiredError",
    "UnauthorizedError",
})

_PERMANENT_AUTH_PATTERNS = (
    "not registered in the system",
    "auth_key_unregistered",
    "authkeyunregistered",
    "auth_key_duplicated",
    "authkeyduplicated",
    "session revoked",
    "user deactivated",
)

# رشته‌های بلندِ شبیه به نشست (base64/hex) نباید به لاگ یا پیامِ خروجِ ربات
# نشت کنند؛ همین کافی است تا safe_error برای نمایش به مالک امن باشد.
_SECRET_RE = re.compile(r"[A-Za-z0-9_\-+/=]{40,}")
_SPACE_RE = re.compile(r"\s+")
_MAX_ERROR_CHARS = 220


class FatalAuthError(RuntimeError):
    """نشست سروش دائماً نامعتبر است؛ توقفِ فوری، بدونِ retry و بدونِ restart.

    ``main.py`` این خطا را می‌گیرد و با ``FATAL_AUTH_EXIT_CODE`` (۴۳) خارج
    می‌شود؛ ``watchdog.py`` با همین کد پروسه را دوباره بالا نمی‌آورد.
    """


class IdentityUnavailable(FatalAuthError):
    """هویت/نشستِ اختصاصیِ این instance در دسترس نیست.

    برای ساختِ کلاینت تنها نشستِ خودِ همان instance مجاز است؛ نبودِ نشستِ
    اختصاصی هرگز با نشستِ ربات دیگر (Foxora / B2 / generic) جبران نمی‌شود.
    زیرِ‌کلاس بودن از ``FatalAuthError`` باعث می‌شود همین مسیرِ خروجِ تمیز
    (کد ۴۳، بدونِ restart-loop) برای آن هم اجرا شود.
    """


class IdentityCheckUnavailable(ConnectionError):
    """هویت در یک probe موقت تأیید نشد؛ به‌تنهایی ابطال نشست نیست.

    RPC timeout/404/پاسخ ناقص نباید به خطای قطعی نشست تبدیل شود. ناظر باید
    probe را ناموفق بداند و مسیرِ recovery محدود را اجرا کند.
    """


def is_permanent_auth_error(error: Any) -> bool:
    """آیا این خطا یعنی نشست برای *همیشه* باطل است (نه مشکلِ شبکه)؟

    تشخیصِ دفاعی بدونِ وابستگیِ سخت به SPlusthon: اول زنجیرهٔ MRO برای نامِ
    کلاس، بعد متنِ خطا. هرگز خودش استثنا نمی‌دهد.
    """
    if error is None:
        return False
    try:
        # خطای خودمان (یا هر خطای دیگری که قبلاً دائم اعلام شده) دائم است؛
        # بدون این، FatalAuthError در مسیرِ rebuild به «خطای موقتِ» تبدیل
        # می‌شد و حلقهٔ اتصالِ بی‌نهایت می‌ساخت.
        if isinstance(error, FatalAuthError):
            return True
        for cls in type(error).__mro__:
            if cls.__name__ in _PERMANENT_AUTH_NAMES:
                return True
        text = str(error).lower()
        return any(pattern in text for pattern in _PERMANENT_AUTH_PATTERNS)
    except Exception:
        return False


def safe_error(error: Any, limit: int = _MAX_ERROR_CHARS) -> str:
    """رشتهٔ تک‌خطی و امن از خطا برای لاگ/پیام (بدون نشست و بدون newline)."""
    if error is None:
        return "unknown error"
    try:
        name = type(error).__name__
        text = str(error)
    except Exception:
        return "unprintable error"
    try:
        text = _SPACE_RE.sub(" ", text).strip()
        # نشست‌ها base64/بلندند؛ قبل از برش، ماسک می‌شوند.
        text = _SECRET_RE.sub("[redacted]", text)
        if limit and len(text) > limit:
            text = text[: max(0, limit - 1)].rstrip() + "…"
        if not text:
            return name
        if text.startswith(name):
            return text
        return f"{name}: {text}"
    except Exception:
        return name


def self_id(me: Any) -> Optional[int]:
    """شناسهٔ حساب از خروجیِ ``get_me`` (یا هر شکلِ دیگر)؛ ``None`` اگر نباشد."""
    if me is None:
        return None
    if isinstance(me, bool):
        return None
    if isinstance(me, int):
        return me if me > 0 else None
    for attr in ("id", "user_id", "self_id"):
        value = (
            me.get(attr)
            if isinstance(me, dict)
            else getattr(me, attr, None)
        )
        if isinstance(value, bool) or value is None:
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    return None


# ---------------------------------------------------------------------------
# شمارندهٔ پیام‌های دریافت‌شده توسط هندلرها
# ---------------------------------------------------------------------------
class ReceiveStatus:
    """شمارندهٔ پیام‌هایی که واردِ هندلرِ پیام شده‌اند.

    ``note()`` هر بار True برمی‌گرداند که لاگ لازم باشد (اولین پیام — یعنی
    حلقهٔ دریافت واقعاً زنده است — و بعدِ هر ``log_every`` پیام) تا لاگِ
    پرنویسِ Termux ساخته نشود. شمارنده همیشه بدونِ استثنا بالا می‌رود.
    """

    def __init__(self, log_every: int = 100):
        self.received = 0
        self.log_every = max(0, int(log_every))
        self.first_at: Optional[float] = None
        self.last_at: Optional[float] = None

    def note(self) -> bool:
        """ثبتِ یک پیام؛ True یعنی همین حالا لاگ کن."""
        try:
            self.received += 1
            now = time.monotonic()
            if self.first_at is None:
                self.first_at = now
            self.last_at = now
            if self.received == 1:
                return True
            if self.log_every and self.received % self.log_every == 0:
                return True
            return False
        except Exception:
            return False

    def reset(self) -> None:
        """صفر کردن شمارنده (مثلاً پس از بازسازی کلاینت)."""
        self.received = 0
        self.first_at = None
        self.last_at = None

    def idle_for(self) -> Optional[float]:
        """ثانیه‌های سپری‌شده از آخرین پیام؛ ``None`` اگر هنوز پیامی نیامده."""
        if self.last_at is None:
            return None
        try:
            return max(0.0, time.monotonic() - self.last_at)
        except Exception:
            return None


# ---------------------------------------------------------------------------
# اتصالِ تأییدشده
# ---------------------------------------------------------------------------
def _backoff_for(backoff: tuple, attempt: int) -> float:
    if not backoff:
        return 0.0
    try:
        index = min(max(0, attempt), len(backoff) - 1)
        return float(backoff[index])
    except Exception:
        return 0.0


def _remember_self_id(client: Any, uid: int) -> None:
    """بهترین تلاش برای در دسترس بودن شناسه روی خودِ کلاینت (قابلِ شکست)."""
    try:
        current = getattr(client, "_self_id", None)
        if isinstance(current, int) and current > 0:
            return
    except Exception:
        pass
    try:
        cache = getattr(client, "_mb_entity_cache", None)
        setter = getattr(cache, "set_self_user", None)
        if callable(setter):
            return  # get_me خودش همین را انجام داده است
    except Exception:
        pass
    try:
        # کلاینت‌های قلابیِ تست معمولاً attribute ساده دارند؛ روی کلاینتِ
        # واقعی _self_id پراپرتیِ بدون setter است و اینجا نادیده گرفته می‌شود.
        object.__setattr__(client, "_self_id", uid)
    except Exception:
        pass


def loop_problem(client: Any) -> Optional[str]:
    """Return a failed SPlusthon service-loop name, if exposed by the client.

    A connected WebSocket is not sufficient: the update dispatcher and
    keepalive loops are separate tasks in the pinned SPlusthon release. Small
    fake clients intentionally omit these attributes and are not rejected.
    """
    for attr, label in (
        ("_updates_handle", "update dispatch loop"),
        ("_keepalive_handle", "keepalive loop"),
    ):
        try:
            if not hasattr(client, attr):
                continue
            handle = getattr(client, attr, None)
            if handle is None:
                return label + " not running"
            done = getattr(handle, "done", None)
            if callable(done) and done():
                return label + " not running"
        except Exception:
            return label + " status unavailable"
    return None


async def _disconnect_after_connect_failure(client: Any) -> None:
    """Best-effort bounded cleanup before retrying a partially failed connect."""
    disconnect = getattr(client, "disconnect", None)
    if not callable(disconnect):
        return
    try:
        result = disconnect()
        if hasattr(result, "__await__"):
            await asyncio.wait_for(result, timeout=5.0)
    except asyncio.CancelledError:
        raise
    except Exception:
        # The original connect error is more useful; the next bounded attempt
        # will start with a new transport state if the library allows it.
        return


async def identify_self(client: Any, timeout: float = 15.0) -> Any:
    """Require a real self identity; keep transient RPC failures recoverable.

    SPlusthon's ``get_me`` returns ``None`` on its explicit Unauthorized
    response. A 404/missing self peer is different: use a read-only GetState
    request to determine whether auth is rejected or only identity lookup is
    unavailable. No session is changed or regenerated here.
    """
    if client is None:
        raise IdentityUnavailable("client is missing; refusing to guess identity")
    get_me = getattr(client, "get_me", None)
    if not callable(get_me):
        raise IdentityCheckUnavailable("get_me is unavailable")

    identity_error = None
    try:
        me = await asyncio.wait_for(get_me(), timeout=max(0.01, float(timeout)))
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if is_permanent_auth_error(error):
            raise FatalAuthError(safe_error(error)) from None
        is_not_found = (
            getattr(error, "code", None) == 404
            or type(error).__name__ == "NotFoundError"
        )
        if not is_not_found:
            raise IdentityCheckUnavailable(
                "get_me unavailable: " + safe_error(error)
            ) from None
        identity_error = error
    else:
        # The pinned SPlusthon implementation catches UnauthorizedError and
        # returns None, which is an explicit auth rejection, not a good probe.
        if me is None:
            raise FatalAuthError(
                "session is not authorized (get_me returned no identity); "
                "run tools/login_primary_once.py"
            )
        if self_id(me) is not None:
            return me
        raise IdentityUnavailable(
            "connected, but the account identity (id) is unavailable"
        )

    # A 404 self-peer response is not proof that the session was revoked.
    # Probe authorization without writing session/entity state.
    try:
        from splusthon.tl.functions.updates import GetStateRequest
        await asyncio.wait_for(
            client(GetStateRequest()), timeout=max(0.01, float(timeout))
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        if is_permanent_auth_error(error):
            raise FatalAuthError(safe_error(error)) from None
        raise IdentityCheckUnavailable(
            "self identity unavailable; auth unconfirmed: " + safe_error(error)
        ) from None

    detail = safe_error(identity_error) if identity_error is not None else "unknown"
    raise IdentityCheckUnavailable(
        "authorization probe accepted; self identity unavailable: " + detail
    )


async def connect_identified(
    client: Any,
    *,
    attempts: int = 3,
    backoff: tuple = (0.0, 0.5, 1.5),
    logger: Any = None,
    connect_timeout: float = 25.0,
    identity_timeout: float = 15.0,
) -> Any:
    """اتصالِ محدود و تأییدِ هویت قبل از اعتماد به سشن.

    هم مرحلهٔ WebSocket connect و هم RPC تشخیص هویت timeout مستقل دارند.
    شکستِ موقت محدود retry می‌شود؛ هیچ RPC یا connect نامحدود معلق نمی‌ماند.
    خطای صریح auth یا هویتِ تنظیم‌نشده هرگز با نشست دیگری جایگزین نمی‌شود.
    """
    if client is None:
        raise IdentityUnavailable("client is missing; refusing to guess identity")

    tries = max(1, int(attempts))
    connect_timeout = max(0.01, float(connect_timeout))
    identity_timeout = max(0.01, float(identity_timeout))
    log = getattr(logger, "log_info", None)

    # --- 1) connect -------------------------------------------------------
    connect_error: Optional[BaseException] = None
    for attempt in range(tries):
        if attempt:
            await asyncio.sleep(_backoff_for(backoff, attempt))
        try:
            # A timed-out/failed connect may have started a partial transport;
            # every retry first bounds its cleanup to avoid duplicate loops.
            await asyncio.wait_for(client.connect(), timeout=connect_timeout)
            connect_error = None
            break
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if is_permanent_auth_error(error):
                await _disconnect_after_connect_failure(client)
                if isinstance(error, FatalAuthError):
                    raise
                raise FatalAuthError(safe_error(error)) from None
            connect_error = error
            await _disconnect_after_connect_failure(client)
    if connect_error is not None:
        raise connect_error

    # --- 2) identify self / verify update-side loops ----------------------
    me_error: Optional[BaseException] = None
    for attempt in range(tries):
        if attempt:
            await asyncio.sleep(_backoff_for(backoff, attempt))
        try:
            me = await identify_self(client, timeout=identity_timeout)
            uid = self_id(me)
            if uid is None:
                raise IdentityUnavailable(
                    "connected, but the account identity (id) is unavailable"
                )
            problem = loop_problem(client)
            if problem:
                raise IdentityCheckUnavailable(problem)
            _remember_self_id(client, uid)
            try:
                client._foxora_identity_checked_at = time.monotonic()
            except Exception:
                pass
            if callable(log):
                try:
                    log(f"SPLUS IDENTITY VERIFIED id={uid}")
                except Exception:
                    pass
            return me
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if is_permanent_auth_error(error):
                await _disconnect_after_connect_failure(client)
                if isinstance(error, FatalAuthError):
                    raise
                raise FatalAuthError(safe_error(error)) from None
            me_error = error

    if me_error is not None:
        await _disconnect_after_connect_failure(client)
        raise me_error
    raise IdentityCheckUnavailable("no identity attempts configured")


# ---------------------------------------------------------------------------
# ناظرِ dispatch (اثباتِ زنده‌بودنِ حلقهٔ دریافت در سطحِ آپدیت)
# ---------------------------------------------------------------------------
class _DispatchObserver:
    """شمارندهٔ آپدیت‌هایی که به لایهٔ هندلر می‌رسند؛ لاگِ محدود و بی‌خطر."""

    def __init__(self, logger: Any = None, log_every: int = 500):
        self.logger = logger
        self.log_every = max(0, int(log_every))
        self.count = 0
        self.failures = 0
        self.first_label = None
        self.first_at: Optional[float] = None
        self.last_at: Optional[float] = None

    def note(self, label: str = "-") -> None:
        try:
            self.count += 1
            now = time.monotonic()
            if self.count == 1:
                self.first_label = label
                self.first_at = now
            self.last_at = now
            should_log = self.count == 1 or (
                self.log_every and self.count % self.log_every == 0
            )
            if not should_log:
                return
            log = getattr(self.logger, "log_info", None)
            if callable(log):
                log(
                    "SPLUS DISPATCH "
                    f"count={self.count} first_update={self.first_label} "
                    f"last_update={label}"
                )
        except Exception:
            pass

    def note_failure(self, error: BaseException) -> None:
        """Report only a bounded, redacted summary of pre-handler failures."""
        try:
            self.failures += 1
            if self.failures <= 3 or self.failures % 100 == 0:
                log = getattr(self.logger, "log_error", None)
                if callable(log):
                    log(
                        "SPLUS DISPATCH FAILED "
                        f"count={self.failures} category={safe_error(error)}"
                    )
        except Exception:
            pass


def install_dispatch_observer(
    client: Any, logger: Any = None, *, log_every: int = 500
) -> Optional[_DispatchObserver]:
    """ناظرِ dispatch را روی کلاینت نصب می‌کند (تکرارِ نصب بی‌خطر است).

    ``_dispatch_update`` (مسیرِ اصلیِ هر آپدیت) و ``_dispatch_event``
    (آلبوم‌ها) پیچیده می‌شوند تا معلوم شود آپدیت واقعاً از حلقهٔ دریافت به
    لایهٔ هندلر می‌رسد — همان اثباتی که لاگِ «receive=awaiting_message» به
    تنهایی ندارد. ناظر هیچ استثنایی تولید نمی‌کند و اگر کلاینت این متدها را
    نداشت (کلاینتِ قلابیِ تست) بی‌اثر است.
    """
    if client is None:
        return None

    existing = getattr(client, "_soroush_health_dispatch_observer", None)
    if isinstance(existing, _DispatchObserver):
        return existing

    observer = _DispatchObserver(logger, log_every=log_every)
    installed = False

    try:
        client._foxora_dispatch_failures = 0
    except Exception:
        pass

    def record_failure(error: BaseException) -> None:
        try:
            client._foxora_dispatch_failures = (
                int(getattr(client, "_foxora_dispatch_failures", 0)) + 1
            )
        except Exception:
            pass
        observer.note_failure(error)
        if is_permanent_auth_error(error):
            try:
                # Keep only a sanitized marker; the raw exception can contain
                # request/entity data and is not needed by the supervisor.
                client._foxora_dispatch_auth_error = FatalAuthError(
                    safe_error(error)
                )
            except Exception:
                pass

    for name in ("_dispatch_update", "_dispatch_event"):
        original = getattr(client, name, None)
        if original is None or not callable(original):
            continue
        if getattr(original, "_soroush_health_observer", False):
            installed = True
            continue

        if inspect.iscoroutinefunction(original):

            async def async_wrapper(*args, _fn=original, **kwargs):
                try:
                    label = type(args[0]).__name__ if args else "-"
                    observer.note(label)
                except Exception:
                    pass
                try:
                    return await _fn(*args, **kwargs)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    record_failure(error)
                    raise

            wrapped = async_wrapper
        else:

            def sync_wrapper(*args, _fn=original, **kwargs):
                try:
                    label = type(args[0]).__name__ if args else "-"
                    observer.note(label)
                except Exception:
                    pass
                try:
                    return _fn(*args, **kwargs)
                except Exception as error:
                    record_failure(error)
                    raise

            wrapped = sync_wrapper

        wrapped._soroush_health_observer = True  # type: ignore[attr-defined]
        try:
            setattr(client, name, wrapped)
            installed = True
        except Exception:
            # بعضی کلاینت‌ها attributeِ سراسری ندارند؛ نصبِ ناظر اختیاری است.
            continue

    if not installed:
        return None

    try:
        object.__setattr__(client, "_soroush_health_dispatch_observer", observer)
    except Exception:
        try:
            client._soroush_health_dispatch_observer = observer
        except Exception:
            pass
    return observer
