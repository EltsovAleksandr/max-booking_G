# 2.10.5 — матрица официальной совместимости (29.12.2026)

Дата проверки всех ссылок: **29 декабря 2026 г.** Проверялись актуальные публичные
справочные материалы, без входа в аккаунты, передачи файлов или ссылок провайдерам.
На 29 декабря устройства не испытывались. [Результаты проверки Apple Calendar от 30 декабря](MOBILE_DEVICE_TEST_PLAN.md) приведены отдельно. Автоматический
парсер icalendar подтверждает структуру файлов, а не возможности приложения.

Обозначения: **Д** — документированная функция (не гарантия работы именно наших
файлов); **Н/Д** — прямо не поддерживается по документации; **?** — официального
подтверждения конкретного свойства не найдено; **П** — предположение/кандидат
на эксперимент, а не подтверждение; **А** — фактический автоматический тест
нашей реализации; **У** — реальное испытание устройства (нет ни одного).
«Веб» означает веб-интерфейс сервиса, не нативное приложение. В каждой ячейке
с Д/Н/Д указан источник из таблицы ниже; ? и П относятся к результату поиска
по указанным для строки официальным источникам.

## Подключение и хранение

| Приложение | Импорт 1 ICS | Импорт нескольких VEVENT | Удалённая подписка ICS | HTTPS URL | webcal | Нужен компьютер? | Обновление/отмена | Отключение / частота |
|---|---|---|---|---|---|---|---|---|
| Apple Calendar iPhone | Д из Mail A1; Файлы/MAX ? | ? A1 | Д A2/A5 | Д адрес календаря A2/A5; частный URL и транспорт проверить | ? безопасный TLS не доказан | Д нет для подписки A2/A5 | Д подписка освежает данные A5; перенос/отмена конкретного UID ? | Д отписка A2; интервал ? |
| Apple Calendar iPad | Д из Mail A3; Файлы/MAX ? | ? A3 | Д A4/A5 | Д URL A4/A5; TLS и bearer проверить | ? | Д нет A4/A5 | Д общие обновления A5; конкретные свойства ? | Д отписка A4; интервал ? |
| Apple Calendar macOS | Д A6 | Д импорт календаря A6 | Д A7 | Д URL A7; проверить TLS и bearer | Д исторический обработчик A8; транспорт не подтверждён, запрещён здесь | Д Mac A6/A7 | Д подписка A7; повторный импорт — снимок, поведение UID ? | Д отписка/настройка автообновления A7 |
| Google Calendar Android | Д веб на ПК G1; нативный обработчик ? | Д веб G1; мобильный ? | Н/Д создать в приложении G2; Д публичный URL через компьютер | Д путь From URL G2 для публичного календаря; частная bearer-ссылка ? | ? G2 | Д компьютер G1/G2 | синхронизация аккаунта Д G3; ICS перенос/отмена ? | Д отписка в Android G4; интервал URL ? |
| Google Calendar iOS | Д веб на ПК G1; нативный ? | Д веб G1; мобильный ? | Н/Д создать в приложении G2; Д публичный URL через компьютер | Д публичный URL G2; частный ? | ? | Д ПК G1/G2 | Д синхронизация аккаунта G3; ICS семантика ? | Д веб G5; мобильное ?; интервал ? |
| Samsung Calendar | Д открыть полученный ICS/сохранить S1 | ? S1 | ? прямая; П через синхронизацию аккаунта S1/S2 | ? | ? | Д не нужен для одиночного S1; подписка ? | Д аккаунты S1/S2; обновление импорта ? | ? подписка; 5–10 мин в S1 относится к появлению аккаунта, НЕ период ICS |
| Яндекс Календарь Android/iOS | Д импорт по файлу Y1/Y2 | Д импорт событий Y1/Y2 | Д веб Y3, read-only; нативное добавление ? | Д адрес .ics, включая закрытый iCal другого сервиса Y3; TLS нашей ссылки проверить | ? | Д веб Y3, необходимость именно ПК ? | Д общие изменения подписки Y3; импорт статичен Y2 | Д веб отписка Y3; от нескольких часов до 2 дней Y3 |
| Outlook Android | Д веб O1; в приложении ? | Д веб O1; мобильное ? | Д веб O1; добавление общей папки O2 НЕ URL; мобильное отображение URL ? | Д адрес веб O1; private bearer ? | ? | Д веб O1; необходимость именно ПК ? | Д веб O1; импорт статичен; перенос/отмена на телефоне ? | Д веб удалить O3; мобильное ?; веб >24ч бывает O1 |
| Outlook iOS | Д веб O1; нативный импорт ? | Д веб O1; мобильное ? | Д веб O1; мобильное shared calendar O2 не доказательство ICS | Д адрес веб O1; private bearer ? | ? | Д веб O1; необходимость именно ПК ? | Д веб O1; на телефоне ? | Д веб удалить O3; мобильное ?; веб >24ч бывает O1 |
| Huawei Calendar (EMUI/HarmonyOS) | ? H1/H2 (создание и экспорт не доказывают импорт) | ? | ? | ? | ? | ? | ? | ? |

Поддержка ввода URL не подтверждает TLS для произвольного обработчика или
совместимость именно с секретным маршрутом TIMEPOLIS. Модель выдаёт исходную
HTTPS-ссылку только после явного действия, не предлагает HTTP и не преобразует
её в webcal. Google прямо описывает публичный календарь; не делаем рабочую
подписку публичной ради совместимости. Outlook mobile поддерживает общие
календари аккаунта, а на Android также добавление календаря устройства O4;
ни то ни другое не является доказательством чтения произвольной ICS-ссылки.

## Семантические свойства

«Д настройки» — документирована настройка в приложении, **не** импорт
соответствующего поля. Без реального испытания UID/SEQUENCE/CANCELLED, число
VALARM, Unicode, emoji, UTC и X-TIMEPOLIS-COLOR на конкретных клиентах не считать
подтверждёнными. Порядок испытаний: Apple → Google → Яндекс → Samsung →
Outlook → Huawei (CHANGE-040).

| Приложение | UID | SEQUENCE | STATUS:CANCELLED | VALARM | Несколько VALARM | Цвет | Кириллица | Emoji | Часовой пояс |
|---|---|---|---|---|---|---|---|---|---|
| iPhone Apple | ? | ? | ? | Д уведомления подписки A2, импорт VALARM ? | ? | Д цвет календаря A2, X-свойство ? | ? | ? | Д показ в другой зоне A9, импорт UTC ? |
| iPad Apple | ? | ? | ? | Д уведомления A4, импорт ? | ? | Д цвет A4, X ? | ? | ? | П UTC-отображение (проверить) |
| macOS Apple | ? | ? | ? | Д может убрать/игнорировать alerts A7; импорт ? | ? | Д цвет подписки A7, X ? | ? | ? | П UTC-отображение |
| Google Android | ? | ? | ? | ? G1/G2 | ? | ? X-свойство | ? | ? | П UTC-отображение |
| Google iOS | ? | ? | ? | ? G1/G2 | ? | ? X-свойство | ? | ? | П UTC-отображение |
| Samsung | ? | ? | ? | ? S1/S2 | ? (в Android API есть MAX_REMINDERS, не обещание Samsung) | ? | ? | ? | П UTC-отображение |
| Яндекс Android/iOS | ? | ? | ? | Д собственные уведомления подписки Y3; VALARM ? | ? | Д цвет подписки Y3; X ? | ? | ? | П UTC-отображение |
| Outlook Android | ? | ? | ? | ? | ? | Д цвет веб O3; X ? | ? | ? | П UTC-отображение |
| Outlook iOS | ? | ? | ? | ? | ? | Д цвет веб O3; X ? | ? | ? | П UTC-отображение |
| Huawei | ? | ? | ? | Д ручное напоминание H1; импорт VALARM ? | ? | ? | ? | ? | П UTC-отображение |
| Наш экспорт/icalendar | А стабильный | А 0→4 | А без VALARM | А | А 0–3 | А X-TIMEPOLIS-COLOR | А | А | А UTC, 9 IANA, обе складки DST |

## Таблица источников

Все ссылки просмотрены/сверены по официальным результатам 29.12.2026.
Речь о документации без фактических испытаний в аккаунтах или на устройствах.

| Код | Официальный источник | Что подтверждает / граница |
|---|---|---|
| A1 | [Apple iPhone: calendar accounts](https://support.apple.com/en-euro/guide/iphone/ipha0d932e96/27/ios/27) | импорт из Mail и URL; не все file handlers |
| A2 | [Apple iPhone: multiple calendars](https://support.apple.com/en-gb/guide/iphone/iph3d1110d4/27/ios/27) | read-only URL, настройки/отписка |
| A3 | [Apple iPad: calendar accounts](https://support.apple.com/en-ca/guide/ipad/ipadee835d39/27/ipados/27) | импорт Mail и URL |
| A4 | [Apple iPad: multiple calendars](https://support.apple.com/guide/ipad/use-multiple-calendars-ipad1b02bf5b/ipados) | read-only URL, уведомления |
| A5 | [Apple iCloud subscriptions](https://support.apple.com/en-ie/102301) | подписка на iPhone/iPad/Mac и синхронизация внутри iCloud при том же аккаунте |
| A6 | [Apple Mac import/export](https://support.apple.com/guide/calendar/icl1023/mac) | импорт файла, выбор календаря |
| A7 | [Apple Mac subscribe](https://support.apple.com/guide/calendar/subscribe-to-calendars-icl1022/mac) | URL, выбор локального/iCloud аккаунта, автообновление, настройки alerts |
| A8 | [Apple macOS scripting archive](https://developer.apple.com/library/archive/documentation/AppleApplications/Conceptual/CalendarScriptingGuide/Calendar-SubscribetoaCalendar.html), [Apple iCloud archive](https://support.apple.com/en-gb/108306) | историческая схема webcal; инструкция Apple для публичного архива допускает HTTP, НЕ использовать для секретов |
| A9 | [Apple iPhone time zone override](https://support.apple.com/en-gb/guide/iphone/iph69525c028/27/ios/27) | меняется отображение, не момент |
| G1 | [Google import](https://support.google.com/calendar/answer/37118?hl=en) | компьютер, ICS, выбор календаря; импорт не синхронизация |
| G2 | [Google subscribe](https://support.google.com/calendar/answer/37100?co=GENIE.Platform%3DDesktop&hl=en) | новые подписки не в приложении Android/iPhone/iPad, публичный URL |
| G3 | [Google sync](https://support.google.com/calendar/answer/151674?hl=en) | синхронизация календарей аккаунта на мобильном устройстве |
| G4 | [Google Android unsubscribe](https://support.google.com/calendar/answer/37188?co=GENIE.Platform%3DAndroid&hl=en) | удаление подписки Android |
| G5 | [Google desktop unsubscribe](https://support.google.com/calendar/answer/37188?hl=en-GB) | отписка в веб |
| S1 | [Samsung Россия](https://www.samsung.com/ru/support/mobile-devices/how-to-sync-data-from-different-calendars-on-samsung-galaxy/) | получение/сохранение ICS одного события, синхронизация аккаунтов |
| S2 | [Samsung Calendar](https://www.samsung.com/my/support/mobile-devices/how-can-i-use-the-calendar-app-on-my-samsung-smartphone/) | учетные записи, отправка события |
| Y1 | [Яндекс mobile import](https://yandex.ru/support/yandex-360/customers/calendar/app/ru/import) | импорт файлов/ссылки, не синхронизация |
| Y2 | [Яндекс web import](https://yandex.ru/support/yandex-360/customers/calendar/web/ru/data-exchange/import) | импорт файла или .ics URL, статичен |
| Y3 | [Яндекс subscribe](https://yandex.ru/support/yandex-360/customers/calendar/web/ru/data-exchange/subscribe-other-calendar) | read-only, закрытый iCal, цвет/уведомления/отписка, часы—2 дня |
| O1 | [Microsoft import or subscribe](https://support.microsoft.com/en-us/outlook/import-or-subscribe-to-a-calendar-in-outlook-com-or-outlook-on-the-web) | веб импорт файла, URL подписки; обновление может занимать более суток |
| O2 | [Microsoft Outlook Mobile shared calendar](https://support.microsoft.com/en-us/outlook/how-do-i-open-a-shared-calendar) | поиск пользователя/ресурса в организации, не raw ICS URL |
| O3 | [Microsoft add/remove calendar](https://support.microsoft.com/en-us/outlook/add-a-calendar-in-outlook-com-or-outlook-on-the-web) | веб цвет и удаление |
| O4 | [Microsoft Android device calendars](https://support.microsoft.com/en-us/outlook/how-do-i-add-a-calendar-that-is-already-on-my-device-to-outlook) | подключение календарей устройства, не прямой URL |
| H1 | [Huawei Use Events EMUI](https://consumer.huawei.com/uk/support/content/en-gb15768929/) / [HarmonyOS](https://consumer.huawei.com/cn/support/content/zh-cn16070813/) | создание/удаление, уведомления, учётные записи; импорт/подписка не найдены |
| H2 | [Huawei data export](https://consumer.huawei.com/en/support/content/en-us00746223/) | выгрузка данных аккаунта, не импорт приложения |
| N1 | [Android Calendar Provider](https://developer.android.com/identity/providers/calendar-provider) | системные intents/разрешения, CRUD |
| N2 | [Android CalendarContract](https://developer.android.com/reference/android/provider/CalendarContract) | структура, MAX_REMINDERS зависит от sync adapter |
| N3 | [Apple EventKit](https://developer.apple.com/documentation/eventkit/accessing-calendar-using-eventkit-and-eventkitui) | iOS 17+: UI, write-only/full access |
| N4 | [Apple accessing event store](https://developer.apple.com/documentation/EventKit/accessing-the-event-store) | write-only не позволяет читать даже свои события |
| B1 | [MAX Bridge](https://dev.max.ru/docs/webapps/bridge) / [FAQ miniapps](https://dev.max.ru/help/miniapps/) | downloadFile HTTPS и клик, openLink внешний браузер, не системный календарь |
| B2 | [MDN Web Share](https://developer.mozilla.org/en-US/docs/Web/API/Web_Share_API) / [PWA sharing](https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/How_to/Share_data_between_apps) | secure context, capability check, gesture; не гарантирует обработчик ICS |
| W1 | [IANA URI Schemes](https://www.iana.org/assignments/uri-schemes) | webcal provisional; не гарантия соответствия HTTPS |
| R1 | [RFC 5545](https://www.rfc-editor.org/rfc/rfc5545.html) / [RFC 5546](https://www.rfc-editor.org/rfc/rfc5546.html) | формат и отличие iTIP от файловой отмены |

## Встроенные браузеры, PWA, мессенджеры

B1: использовать MAX Bridge downloadFile только после реального клика и только
для доверенного HTTPS-файла, а openLink — для страницы в обычном браузере.
Не переадресовывать secret URL через мост, рекламные/аналитические SDK или
внешние redirect-сервисы. FAQ упоминает `<a download>` при открытом CORS, но
описание Bridge предупреждает о неполной поддержке href. Поэтому прямой
downloadFile с проверкой возможностей предпочтительнее; испытания на
разных версиях MAX обязательны. Не вызывать неизвестную JS-интеграцию.
Browser/PWA: Web Share возможен лишь при наличии API/поддержки типа файла,
после явного жеста. Даже положительный canShare не подтверждает приложение
календаря. Доступность открытия .ics в мессенджере/Files зависит от OS,
приложения и MIME. Не считать PWA нативной интеграцией. Не сохранять
секретную ссылку, feed или ответ загрузки в service worker/cache/telemetry.

Ни один источник не является результатом собственного device-test.
