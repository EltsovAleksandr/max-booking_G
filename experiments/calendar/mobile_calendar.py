"""Presentation-only mobile connection choices. No network, UA or authorization."""
from dataclasses import dataclass
from enum import StrEnum

from .calendar_subscriptions import SubscriptionStatus, positive_id
from .subscription_repository import SubscriptionRepository
from .subscription_tokens import AccessDenied, token_digest, SecretLink, SubscriptionError, secret_link


class Platform(StrEnum):
    IPHONE = "iphone"
    IPAD = "ipad"
    ANDROID = "android"
    MACOS = "macos"
    WINDOWS = "windows"
    UNKNOWN = "unknown"


class Context(StrEnum):
    BROWSER = "browser"
    MOBILE_BROWSER = "mobile_browser"
    MAX = "max"
    PWA = "pwa"
    UNKNOWN = "unknown"


class Provider(StrEnum):
    APPLE = "apple"
    GOOGLE = "google"
    SAMSUNG = "samsung"
    YANDEX = "yandex"
    OUTLOOK = "outlook"
    HUAWEI = "huawei"
    UNKNOWN = "unknown"


class Goal(StrEnum):
    SINGLE = "single"
    SUBSCRIBE = "subscribe"


class Method(StrEnum):
    DOWNLOAD = "download_ics"
    OPEN = "open_ics"
    HTTPS = "subscribe_https"
    WEBCAL = "subscribe_webcal"
    COPY = "copy_link"
    MANUAL = "manual_setup"
    NATIVE = "future_native_calendar"


class Evidence(StrEnum):
    DOCUMENTED = "documented"
    TRY = "device_test_required"
    CONDITIONAL = "conditional"
    DEFERRED = "deferred"


@dataclass(frozen=True, slots=True)
class Choice:
    method: Method
    evidence: Evidence
    instruction: str
    available: bool = True


@dataclass(frozen=True, slots=True)
class ConnectionPlan:
    choices: tuple[Choice, ...]
    warning: str
    needs_user_action: bool = True


WARNING = ("При подключении или импорте выбранный календарь может получить данные "
           "и хранить копии. Ссылка секретна; не пересылайте её. Отзыв прекращает "
           "будущую выдачу, но не удаляет скачанное. Обновления и напоминания "
           "зависят от календаря; мгновенная синхронизация не обещается.")


def connection_plan(platform: Platform, context: Context, provider: Provider,
                    goal: Goal) -> ConnectionPlan:
    """Return instructions, never URLs, claims of device support or actions."""
    if not (isinstance(platform, Platform) and isinstance(context, Context)
            and isinstance(provider, Provider) and isinstance(goal, Goal)):
        raise SubscriptionError("Invalid calendar connection context")
    if goal is Goal.SINGLE:
        download = ("Скачать файл через HTTPS; в MAX — через проверенный downloadFile, "
                    "при отсутствии поддержки открыть обычный браузер."
                    if context is Context.MAX else "Скачать файл ICS; сохранить в Файлы/Загрузки.")
        apple_mobile = provider is Provider.APPLE and platform in (Platform.IPHONE, Platform.IPAD)
        apple_mac = provider is Provider.APPLE and platform is Platform.MACOS
        manual = (
            "Apple документирует импорт из Mail; открытие из Файлов/MAX требует проверки."
            if apple_mobile else
            "Mac: Календарь → Файл → Импорт; выбрать отдельный календарь."
            if apple_mac else
            "Samsung: открыть полученный ICS и сохранить событие; проверить выбор календаря."
            if provider is Provider.SAMSUNG else
            "Google: на компьютере Настройки → Импорт и экспорт → выбрать файл и календарь."
            if provider is Provider.GOOGLE else
            "Яндекс: Импорт → Из файла; выбрать отдельный календарь."
            if provider is Provider.YANDEX else
            "Outlook в веб-версии: Добавить календарь → Загрузить из файла."
            if provider is Provider.OUTLOOK else
            "Если системный обработчик недоступен, сохранить файл и проверить "
            "документацию приложения; автоматический импорт не гарантирован.")
        choices = [
            Choice(Method.DOWNLOAD, Evidence.CONDITIONAL, download),
            Choice(Method.OPEN, Evidence.TRY,
                   "Открыть файл через системное меню; выбрать тестовый календарь, если доступен."),
            Choice(Method.MANUAL, Evidence.DOCUMENTED if apple_mobile or apple_mac or provider in (
                Provider.GOOGLE, Provider.OUTLOOK, Provider.YANDEX, Provider.SAMSUNG) else Evidence.TRY,
                manual),
        ]
    else:
        apple = provider is Provider.APPLE and platform in (
            Platform.IPHONE, Platform.IPAD, Platform.MACOS)
        web = provider in (Provider.GOOGLE, Provider.YANDEX, Provider.OUTLOOK)
        instruction = (
            "Календарь → Календари → Добавить календарь → Добавить подписной календарь; "
            "на Mac: Файл → Новая подписка." if apple else
            "Google: на компьютере Другие календари → По URL; частная bearer-ссылка "
            "не подтверждена; не делайте календарь публичным." if provider is Provider.GOOGLE else
            "Яндекс: веб-версия → Добавить → Подписаться." if provider is Provider.YANDEX else
            "Outlook в веб-версии: Добавить календарь → Подписаться из Интернета."
            if provider is Provider.OUTLOOK else
            "Проверьте наличие подписки по URL в выбранном приложении. Если её нет, "
            "используйте отдельный ICS-файл или документированную веб-версию.")
        choices = [
            Choice(Method.COPY, Evidence.CONDITIONAL,
                   "После подтверждения скопировать HTTPS-ссылку вручную; не отправлять в аналитику."),
            Choice(Method.HTTPS, Evidence.DOCUMENTED if apple or (
                web and provider is not Provider.GOOGLE) else Evidence.TRY,
                instruction),
            Choice(Method.MANUAL, Evidence.DOCUMENTED if apple or web else Evidence.TRY,
                   instruction + (" В MAX при необходимости открыть обычный браузер без пересылки секрета."
                                  if context is Context.MAX else "")),
            # Link-handler support is not proof of encrypted transport. Do not
            # transform https:// into webcal:// or webcals:// in this prototype.
            Choice(Method.WEBCAL, Evidence.DEFERRED,
                   "Не использовать: транспорт конкретного обработчика не подтверждён.", False),
        ]
    choices.append(Choice(Method.NATIVE, Evidence.DEFERRED,
                          "Будущая нативная интеграция с явным действием и разрешениями.", False))
    return ConnectionPlan(tuple(choices), WARNING)


def _checked_route(link: SecretLink, *, trusted_base_url: str,
                   user_confirmed: bool) -> SecretLink:
    """Return the existing opaque secret only to the caller's explicit copy UI.

    Caller must freshly authorize the current link using existing manager;
    confirmation is not authentication. Validate same canonical route; no
    redirect, provider deep link, scheme rewrite, clipboard or network I/O.
    """
    if user_confirmed is not True:
        raise SubscriptionError("Explicit user action required")
    if type(link) is not SecretLink:
        raise SubscriptionError("Invalid calendar link")
    try:
        expected = secret_link(trusted_base_url, link.token)
        if expected != link:
            raise SubscriptionError("Invalid calendar link")
    except (ValueError, TypeError, AttributeError):
        raise SubscriptionError("Invalid calendar link") from None
    return expected


def confirmed_copy(link: SecretLink, *, trusted_base_url: str, user_confirmed: bool,
                   repository: SubscriptionRepository, authenticated_profile_id: int,
                   subscription_id: int) -> SecretLink:
    """Trusted adapter supplies the verified session profile, repo and route.

    Only validate a secret already held by the caller. Never recover a token
    from storage. Actual clipboard access remains outside this prototype.
    """
    positive_id(authenticated_profile_id)
    positive_id(subscription_id)
    checked = _checked_route(link, trusted_base_url=trusted_base_url,
                             user_confirmed=user_confirmed)
    with repository.read_transaction() as tx:
        record = tx.find_digest(token_digest(checked.token))
        if (record is None or record.subscription.id != subscription_id
                or record.subscription.profile_id != authenticated_profile_id
                or record.subscription.status is not SubscriptionStatus.ACTIVE
                or not tx.profile_active(authenticated_profile_id)):
            raise AccessDenied("Calendar unavailable")
        # Same live scope check as feed reads, without updating last_used_at.
        tx.feed_snapshot(record.subscription)
        return checked
