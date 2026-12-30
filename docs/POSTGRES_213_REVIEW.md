# 2.13 · проверяемая модель PostgreSQL (CHANGE-056)

Исходный SHA `e238a217474d812e32f541a67bc5df2fda652c6b`, ветка `feature/2.13-postgres-migrations`. Основание AGENTS.md: миграции, пока недопустимые в пилоте, и изолированные эксперименты. Во время работы main получил CHANGE-057 (`6a2d124`, только документы): TOTP основной второй фактор, усиленная защита суперадминистратора. Изучены требования, рабочий код исходного коммита не изменился. Чужие документы не перезаписываем. Владелец и Codex продолжают согласовывать резервные способы и восстановление.

## Матрица 20 таблиц

PK/UK/FK ниже означают первичный, уникальный и внешний ключ; PK/UK уже создают индексы. Все идентификаторы bigint, время TIMESTAMPTZ. В исходнике FK без каскада (NO ACTION), поэтому удаление не является готовой политикой хранения. «Вариант» означает только эксперимент, не принятое решение. Владение данными — область доступа приложения, не право на DDL (объекты принадлежат отдельному мигратору).

| Таблица, зависимости | Ключи, проверки и индексы исходника | Область данных / удаление / отличия целевой модели | Основание |
|---|---|---|---|
| user_profiles | PK id, active, временные отметки | Личный профиль; ссылки из многих таблиц блокируют hard-delete. Вариант отдельной транзакции разъединения, без автоматического восстановления/объединения; аварийная блокировка отзывает сессии, не переводит роль. | 012,016,053,054,057 |
| channel_links → profiles | PK id, UK(channel,external_user_id), UK(profile_id,channel), nonblank | Личный вход, не CRM телефон; подтверждение адаптером. Вариант verified_at, составной ключ для сессии; удаление привязок с зависимыми сессиями. Последний вход, конфликт привязок/возврат номера — будущая авторизованная операция, не автоматический merge. | 053,054,057 |
| organizations | PK id, nonblank name/timezone, active | Бизнес, IANA проверяет приложение; архивирование отдельно от окончательного удаления, не каскадить личную историю. У активной обязателен основной владелец, закрытие не означает физическое удаление. | 008,012,013,016 |
| organization_owners → org/profile | PK(org,profile), partial unique(org) WHERE primary AND active; ix(profile,org) | Владение отдельно от должностей. Исходник проверяет максимум одного, не минимум; вариант deferred constraint + сериализация передачи; удаление последнего активного основного запрещено до передачи/закрытия. | 012,016,055 |
| staff → org/profile nullable | PK id, UK(org,id), UK(org,profile), nonblank display_name | Карточка мастера бизнеса, необязательный verified link. Отвязка при удалении профиля; прежние визиты не стираются. Не автоприём при восстановлении. | 008,029,043,055 |
| positions → org | PK id, UK(org,id), UK(org,name), scope none/own/org, nonblank | Должность бизнеса; системные названия, полные матрицы прав и история переименований пока вне ядра; запрет удаления при назначениях. | 029,031,055 |
| position_permissions → org/position via tenant FK | PK(org,position,permission), nonblank | Права организации; scoped role, не платформа; удаление/редактирование требует аудита, не распространять на другие org. | 029,031,043 |
| employees → org/profile/position tenant | PK id, UK(org,profile) | Членство; точный org/staff/profile/member (2.12.2); не оживлять отозванное, удаление профиля разрывает членство. Производственная история повторного приёма остаётся отдельной задачей. | 029,043,055 |
| client_cards → org/profile nullable | PK id, UK(org,id), UK(org,profile), UK(org,id,profile), nonblank name | Карточка бизнеса, гость без профиля и телефона разрешён. Нет merge по телефону. Вариант отделяет FK карточки от снимка участника визита; отвязка не выдаёт старую историю другому профилю. Контакты только при отдельном основании/сроке. | 008,012,013,053,055 |
| services → org | PK id, UK(org,id), nonblank, duration>0, price>=0 | Каталог организации; прошлые снимки не меняются, FK/назначения препятствуют удалению; отключение услуги, позже архив. | 008,012,055 |
| staff_services → staff/service composite org FK | PK(org,staff,service); ix(org,service,staff) | Назначение бизнеса; активность проверяется в транзакции, старые записи держат FK. Отключение, а не уничтожение исторической связи. | 008,055 |
| staff_schedule → org/staff | PK id; weekday 1–7, bounds 0..1440; GiST EXCLUDE staff/weekday/int4range | График в local minutes, без slots. Изменения сериализованы org lock с запретом конфликтного будущего визита; при физическом удалении staff сначала разрешить зависимости. | 008,055 |
| schedule_exceptions → org/staff | PK id, CHECK closed/null или replace/block/minutes; ix(org,staff,date), partial UK closed(staff,date) и interval(staff,date,kind,start,end) | Исключения бизнеса. Ядро запрещает смешивать closed с интервалами; вариант DB trigger с блокировкой org для прямого DML. | 008,055 |
| bookings → org, profile, assignment, card | PK id, UK(org,id), triple FK card/profile (исходный барьер), tenant FK assignment; CHECK finite time, duration equality, price>=0, version>0, status/cancelled, names; partial GiST EXCLUDE noncancelled; ix(org,start,id), (profile,start,id), (org,staff,start,id) | План визита/личная история участника. Вариант nullable profile + обязательный pair FK(org,card), проверка текущей привязки при INSERT, запрет перепривязки прежнего визита. Не считать плановую цену фактической оплатой. Организация закрыта — личная история сохраняется, физическая очистка и независимый снимок расходов требуют отдельного решения. | 008,012,013,016,037,043,055 |
| booking_history → org/booking, actor | PK id, UK(booking,version); JSON безопасных before/after | История версий; append only обычной ролью, отделить actor при удалении профиля в варианте, без каскадного удаления визита. Полные состояния факта/спора отдельно. | 012,013,031,055 |
| booking_operations → org/actor/booking | PK(org,actor,operation_id), fingerprint, composite booking FK | Идемпотентность, не токен авторизации; при удалении самого профиля ключи отзываются вариантом, не передаются новому. Срок хранения не задан. | 055 |
| audit_actions → org/actor | PK id, safe JSON, actor/object; FK org/profile | Журнал бизнеса, реальный исполнитель, без секретов; app append-only, вариант сохраняет запись с nullable actor после удаления; остаточные псевдонимные идентификаторы и сроки требуют отдельного решения. Платформенный аудит не смешивать. | 031,043,054,057 |
| organization_settings → org | PK org, schedule_version, offer_version | Раздельные версии графика/предложения, не брони/события/доставки. Сроки архива не вводим, при будущем purge зависимость отдельно. | 008,035,055 |
| notification_settings → org | PK org, enabled, array, максимум 3, 15..10080, unique | Настройки организации; стандарт 1440/120. Не путать с VALARM/персональной подпиской. | 015,037,040 |
| notification_intents → org/booking/recipient | PK id, UK(booking,booking_version,kind), due_at, superseded | Намерения без доставки, старые reminders superseded; вариант гость без профиля не создаёт адресного intent, при удалении профиля pending intents удаляются, никакой рассылки. Срок хранения доставки и SMS не согласованы. | 013,015,035,055 |

Слой исходника содержит именно 20 таблиц, 146 столбцов, 96 ограничений, 45 индексов. Реальный каталог исторического `p213_02` сравнен с отдельно созданной старой демосхемой, все определения столбцов, CHECK/FK/EXCLUDE, частичных индексов и имён совпали. Создание проверяемой схемы выполнялось только Alembic, не create_all. Данные прежней SQLite не импортировали.

## Границы идентификации и безопасности

Утверждено CHANGE-053/054/057: единый профиль, один внешний аккаунт на канал и уникальность провайдера; MAX/Telegram/телефон/SMS/email/Yandex/VK, затем Apple/Google/passkey; QR отдельный запрос и отдельная сессия; 10 одноразовых резервных кодов; TOTP основной второй фактор; обязательная проверка владельцев и суперадминистратора, добровольная у клиентов; журнал входов, уведомление нового устройства, экстренный отзыв. Для суперадминистратора два независимых резерва (пара НЕ выбрана), подтверждение особо важных действий, аудит фактического исполнителя, уведомление каждого входа, отзыв всех сеансов, не восстановление только SMS/email. Биометрию платформа не хранит.

Предлагаем структуру отдельного экспериментального пакета: channel verified_at и profile/link FK, сессия с digest/expiry/revoke/second_factor_at; одноразовый login request с собственным digest, целевым запросом/подтверждающим сеансом и одноразовым consume; фактор (тип и защищённая ссылка на будущий материал, не открытый секрет); набор + ровно 10 позиций кодов при выпуске, digest, used/revoked; события входов UTC/device/location nullable без выдуманного расположения, отдельное событие блокировки/отзыва. Реальная криптография TOTP/passkey, адаптеры, срок сессий/истории, пары резервов, полномочия поддержки, каналы уведомлений и восстановление при потере всех входов здесь не выбираются. Схема не является реализацией аутентификации. Тестовые доказательства не разрешают пилот.

## 2.13.1 — исходная версия, проверена 30.12.2026

На новом экземпляре PG17.12 arm64, собственный UUID/loopback/volume, отдельные мигратор и app, база booking_test:
- `alembic -c experiments/postgres213/alembic.ini upgrade p213_02` exit 0.
- Реальный baseline: guest card без профиля создаётся, booking NULL profile SQLSTATE 23502; DELETE profile с карточкой 23503; снятие primary у единственного владельца успешно COMMIT (дефект).
- На ранней ревизии в app role созданы владелец, организация, мастер, услуга, назначения/график, профиль клиента, привязка, booking v1→v2, цена 250000 копеек и история/аудит. После опыта primary восстановлен; сохранён внешний synthetic snapshot для сравнения upgrade.
- Два явных исторических пакета p213_01 (identity/org/team/audit) и p213_02 (staff/catalog/cards/scheduling/booking/history/intents). Замороженный SQL, не импорт моделей. Отдельная таблица версий, guard проверяет реальную БД, роль, версию, marker, владельца пространства на каждом подключении. Downgrade только явно помеченный disposable namespace. Старые миграции не менялись.

Следующие разделы будут добавлены после испытаний вариантов и полного прогона.

## 2.13.2 — семь независимых ревизий, технические варианты

| Ревизия | Зависит от | Содержимое и обратные зависимости |
|---|---|---|
| p213_01 | base | Замороженные профили, привязки, организации, владельцы, роли/права, журнал, версии |
| p213_02 | 01 | Замороженные карточки, мастера, услуги, назначения, график/исключения, записи/история/операции/намерения |
| p213_03 | 02 | Pair FK карточки, nullable participant и actor истории/аудита; запрет перепривязки исторических визитов; обязательный основной владелец, запрет closed+интервалы в SQL |
| p213_04 | 03 | Кандидат storage boundaries: verified_at, sessions, login requests, factors, recovery set/codes, login events, календарные digest handles, active sessions, атомарный отзыв при блокировке |
| p213_05 | 04 | Невозврат отозванного набора/использованного кода/календарного digest; отзыв незавершённых запросов при отзыве сеанса |
| p213_06 | 05 | Защита последнего подтверждённого входа (сериализация по профилю); восстановление и замена последнего входа не реализованы |
| p213_07 | 06 | Только мигратор из изолированного административного эксперимента может отвязать участника уже существующего визита; app не может это сделать прямым UPDATE |

Ревизии в `experiments/postgres213/migrations/versions` и таблица `alembic_version_213` в отдельном namespace; штатный `migrations/` и `alembic.ini` не менялись. SQL v01/v02 сгенерирован один раз из исходника и зафиксирован; ревизии не импортируют изменяемые приложения, нет autogenerate/create_all. Остальные ревизии явный DDL. Никаких постоянных миграций/данных в рабочей БД. Downgrade обратным порядком, без CASCADE или удаления несовместимых строк для обхода ограничений. Только пустая одноразовая схема с флагом и меткой администратора; populated downgrade не обещаем (r03 возврат исходного NOT NULL/triple FK закономерно отвергает гостя и отвязку). Транзакция отдельной ревизии откатывается полностью, ранее завершённые ревизии остаются. Не использовать stamp вместо DDL.

### Изоляция среды

`lab.py` создаёт совершенно новый локальный Docker-контейнер postgres:17.12 с уникальным именем/volume и UUID admin marker, публикует только 127.0.0.1 на случайном порту, проверяет pin Docker endpoint из 2.11. Администратор создаёт btree_gist и namespaces, владеет контрольным marker. `tp213_migrator` владеет только зарегистрированным namespace, не superuser и без CREATE database/schema public/TEMP; `tp213_app` — без членства в других ролях, без CREATE anywhere/DDL/TEMP и без доступа к таблице версий/сессиям/секретным digest. Grant DML на таблицы ядра и sequence usage, аудит/история/идемпотентность append-only. Старый `booking_migrator` отдельный, только для прежних тестов в том же **новом** синтетическом экземпляре; его доступ к public и CREATE schema не переносится в прикладную роль эксперимента. Для будущего production разделить роли ещё строже: DDL, backend, auth/retention, backup; не использовать legacy role. Один app lab login имеет DML на зарегистрированные синтетические пространства одного экземпляра; namespace selector и marker не являются пользовательской авторизацией/RLS.

Guard до соединения требует явные флаги, конкретный UUID instance/run, host 127.0.0.1, имя booking_test, раздельные парольные переменные. Каждый физический SQLAlchemy connect проверяет current_database, current_user/session_user, 17.12, запись marker, владельца пространства и отсутствие повышенных прав. Admin проверяет фактическую БД и уникальный marker, операции Docker привязаны к проверенному ID/имени/volume. Системные часы нужны только для runtime БД/security expiry, не для детерминированных тестов записи. Никакие рабочие секреты/данные не читаются. Пароли в файлах 0600 вне Git; выводятся только не секретные имена и пути. Не запускать direct psql, если отсутствует marker. Никогда не использовать production и не удалять чужие namespace.

### Три варианта домена

1. **Гость:** владелец через `VariantCore` создаёт именованную карточку без контакта и профиля, сервер использует предложение и график в org transaction. Pair FK всегда применяется (даже NULL profile), INSERT сверяет profile_id с текущей привязкой карточки под блокировкой; UPDATE не может усыновить гостевой визит или перебросить старый профиль. Совпадение телефона не даёт доступ к прошлой истории. Гостевой booking/cancel/move сохраняет audit и обычную идемпотентность; `BookingCore._record` единственная минимальная правка прежнего ядра — не генерирует адресный intent при NULL получателе. Никакой скидки/доставки/финансовой функции, новых HTTP endpoints нет.
2. **Удаление:** два явно именованных варианта **redact / retain**, без default, без планировщика или реальной очистки; только зарегистрированный disposable run под отдельной миграционной ролью. Сначала блокировка и проверка основного владения, разрыв booking/card/staff link, отзыв сессий, удаление связей каналов/факторов/кодов/запросов/событий входа, отзыв календарного digest с tombstone, удаление membership/owner и ключей операций/intent получателя, nullable actor истории/audit, удаление профиля. При redact контакты связанных карточек и снимков визитов заменяются нейтральным именем и NULL phone; retain иллюстрирует бизнес-хранение только при отдельном правовом основании и сроке **не выбрано**. Остаточные внутренние идентификаторы в ранее записанных safe_values, хранение псевдонимных audit и digest tombstone требуют отдельной политики. Никаких реальных контактных данных. Ошибка посередине — rollback. Отвязка мастера сохраняет его бизнес-карточку и прежние визиты. Обязательность жизненного цикла удаления будущих визитов/уведомлений и полный purge после архива не реализованы: тест закрытой организации проверяет сохранение личной истории на существующих данных, не утверждает очищенную физически организацию. Эксперимент удаления должен выполняться offline/в остановленном синтетическом контуре; production-lock order между всеми профилями/организациями, доставка, внешние факторы и политика восстановления требуют отдельного дизайна.
3. **Владение:** partial UK по org для максимум одного активного primary сохранён. Deferred constraint trigger проверяет минимум одного к COMMIT активной организации, включая INSERT org, смену активности, INSERT/UPDATE/DELETE owners. BEFORE owner trigger блокирует org; проверяется READ COMMITTED; передача в одной транзакции с expected primary, прежний primary retire (вариант; другие совладельцы остаются), новый основной и audit одного реального actor. Блокировка входа профиля и прекращение владения различны; emergency disable не передаёт бизнес. Ноль/два/передача, конкурентная передача и искусственный сбой, закрытие/восстановление, удаление владельца до передачи/закрытия проверены. Выбор схемы административного восстановления без владельца и второй фактор для передачи остаются в требованиях, не реализованы.

### Вход/безопасность: границы не равны рабочей аутентификации

Сессия принадлежит подтверждённой привязке того же профиля; digest 32 bytes, срок передаётся явно, revoke необратим; второй фактор фиксируется отдельно, SMS после phone того же профиля не считается независимым. Новая выдача сессии проверяет active и verified link, смена/отключение привязки, отзыв сеанса или блокировка профиля отзывают незавершённые одобренные запросы. QR-запрос отдельный digest/expiry/explicit approval actor session/consume; невозможен повтор/чужая сессия; никаких внешних запросов. TOTP основной, `security_factors` содержит только тип и ссылку на будущий защищённый материал, не seed. Десять позиций кодов с digest, активный набор один, deferred count, один use в конкурентном UPDATE; отзыв не воскрешается. Смена/выпуск/проверка настоящих факторов и доказательство личности не реализованы. Отдельная история входов: device/location nullable, никакой выдуманной геолокации, и никакой автоматической рассылки. Кандидат `calendar_subscription_handles` — только граница FK/immutable digest/revocation при удалении, не полноценное хранилище подписок (нет scope/settings/authority versions/outbox/replay). Существующий модуль календарей в памяти не изменён.

CHANGE-057: основной TOTP, резервная пара для суперадминистратора, запрет SMS/email-only recovery, повторное подтверждение важных действий, уведомление каждого входа, экстренный logout всех сессий, отдельный платформенный audit. Будущий guard должен проверять **современную** сессию/фактор до первого привилегированного действия даже после смены роли, не доверять известному устройству; здесь нет production identity adapter, полномочий Super Admin и программного восстановления. Конкретная пара резервов, способ подтверждения полного восстановления, срок действия сессии, retention событий и контактов, организация/полномочия поддержки остаются на согласовании. В первой постоянной ревизии только после утверждения: версии модели security и retention уточнить; новые user-facing права не добавлять этим экспериментом.

## Фактические проверки до публикации и повтор из GitHub

MacBook M1, macOS 27.0.1, Docker 29.10.1 aarch64 8 CPU/7.75 GiB, Python 3.12.10, SQLAlchemy 2.0.59, Alembic 1.20.1, psycopg 3.3.11, PostgreSQL 17.12, Chrome 159.0.8154.113, Playwright тестовый, sandbox включён. Для 100 соединений новый lab задаёт max_connections=160.

- На исходной p213_02 реальный каталог 20/20, ранняя запись v2 после upgrade и фактического restart PostgreSQL: **все 20 таблиц, цена 250000, 2 history, membership неизменны**, только новое nullable verified_at. Сравнение head: исходные столбцы/constraints/indexes сохранены за исключением трёх nullability, одного triple FK и явно ожидаемых pair FK/index, verified_at/unique и двух deferred primary checks. Повторный upgrade без изменений.
- 24 новых теста (1 конфигурационный + 23 реальные PG) `experiments.postgres213.test_live` успешно на p213_07, включая актуальные права, гостя, SQL FK/CHECK, profile deletion rollback & два варианта контактов, владелец и две конкурентные передачи, два concurrent unlinks / code uses, одноразовые login requests, привязка, отказ app DDL/секретов и мигратор extension/drop schema. Проверки проводятся только на отдельной disposable Alembic схеме.
- Реальные прежние 170/170 с PostgreSQL Live и 526/526 календарных =696/696, без пропусков. Обычный прогон 170 обнаружено, 121 OK/49 live skipped. Реальные три прежние Chromium-сценария (demo schema): basic; audit 409, pagination 51/100/1000, потерянный ответ; access 3×5, 6 точных отзыва и 6 audit; все exit 0.
- На Alembic-created schema под tp213_app повторено **39 из прежних интеграционных сценариев**, три из них выполнены только в старом полном наборе: test_schema_create_drop_create (испытание create_all, не применимо к app без DDL), test_profile_and_owner_rights_rechecked_after_selection и test_owner_rights_lost_between_read_and_write (прямое снятие единственного primary изначально разрешалось, запрещено новым deferred check, заменено проверками атомарной передачи/нулевого владельца). 18 core, 6 API, 15 access — все успешно с отдельным чистым namespace каждого класса, как прежние fixtures. 100 независимых backend PID — 1 success/99 EXCLUDE (1,544 с). Первоначальный повтор всех 39 поверх уже заполненного общего namespace дал две ошибки fixture: первые 50 организаций не содержали поздних объектов. Разделены test fixtures, ожидания API/пагинации не ослаблялись. Дополнительно настоящий Chromium basic с тем же UI/API на чистом Alembic namespace, app role, настоящее app restart exit 0. Не подключались реальные устройства/провайдеры.
- Реальный migration-cycle: wrong target/no flag/offline/wrong run отказ exit 1; умышленно конфликтующая таблица после первых DDL p213_04 вызвала exit 1, независимый SQL подтвердил unchanged p213_03, полный каталог/ACL идентичны, verified_at/session tables не созданы. Удалён только наш probe; retry head, repeat head, downgrade-no-flag отказ, empty disposable downgrade base, re-upgrade — exit 0 на разрешённых командах; полный catalog/ACL head совпал.
- Первый реальный backup и restore на втором новом PG17.12, head p213_06 до последнего hardening 07. 28 таблиц с версией, 66 строк, 151 constraints, 68 indexes, 17 triggers, 15 functions, права и sequence значения совпали. PostgreSQL dump deparser переписал **ровно три** CHECK с VARCHAR ARRAY cast в эквивалентный cast элементов (`status`, `schedule_scope`, `kind_bounds`); первый строгий bytewise compare обнаружил разницу. Проверена ровно эта эквивалентная перепись, все иные части каталога сравниваются строго; на restored DB три invalid UPDATE/INSERT отклонены 23514, overlap 23P01, app DDL 42501. Реальное ядро прочитало cancelled v3 + три версии истории, confirmed price, member. Backup незатронут, restore не выполнялся поверх источника. Повтор опубликованного p213_07 выполнен на новых инстансах, см. ниже.

## Запуск на MacBook M1 (только новый синтетический lab)

Из корня отдельного checkout feature-ветки, Python 3.12 с существующими test requirements, Docker Desktop Linux context. Папка внешняя, не внутри репозитория. Действующий Docker compose НЕ трогать. Если Docker context другой локальный, выбрать его явно; remote/TCP запрещены.

~~~sh
export TP213_ENABLE=1 BOOKING_PG_TARGET=test DOCKER_CONTEXT=desktop-linux
AUDIT=$(mktemp -d "$HOME/pg213-audit.XXXXXX")
python -m experiments.postgres213.lab start "$AUDIT/source"
# Выводит единственный путь к run-<UUID>.env; скопировать ТОЛЬКО путь:
source "$AUDIT/source"/run-*.env
# ОДНА команда создаёт все предметные таблицы через Alembic:
python -m alembic -c experiments/postgres213/alembic.ini upgrade head
python -m alembic -c experiments/postgres213/alembic.ini current
python -m alembic -c experiments/postgres213/alembic.ini upgrade head
~~~

Для отдельного доказательства populated upgrade вместо первой команды head выполнить `upgrade p213_02`, затем `BOOKING_CORE_TESTS=1 python -m experiments.postgres213.baseline --output "$AUDIT/early.json"`, upgrade head. Сохранить путь env, `python -m experiments.postgres213.lab restart "$AUDIT/source"` (обновляет dynamic loopback порт в зарегистрированных env; **заново source тот же файл**). Подготовить данные к резервной копии и сверить исходное состояние:

~~~sh
python -m experiments.postgres213.backup_check prepare --early "$AUDIT/early.json" --manifest "$AUDIT/source-manifest.json"
RUN="$TP213_RUN"
python -m experiments.postgres213.lab backup "$AUDIT/source" --run "$RUN"
python -m experiments.postgres213.lab start "$AUDIT/restore" --empty
python -m experiments.postgres213.lab restore "$AUDIT/restore" --source "$AUDIT/source" --run "$RUN"
source "$AUDIT/restore/run-$RUN.env"
python -m alembic -c experiments/postgres213/alembic.ini current
python -m experiments.postgres213.backup_check verify --manifest "$AUDIT/source-manifest.json"
~~~

Второй экземпляр имеет другие пароли/instance marker и volume, такой же schema name для проверки dump; ACL и владельцы воспроизводятся, только admin вызывает pg_dump/pg_restore через pinned ID. После ошибки сохранять исходный volume, backup и фактический target; повтор на **третьем пустом** экземпляре, не DROP/restore поверх старого. Verify сравнивает data/ACL/catalog/sequences до отрицательных INSERT; отклонённый INSERT может увеличить identity sequence (нормальное поведение PostgreSQL), поэтому второй verify нужен на свежем восстановлении. Не публиковать dump, env или сырые rows.

Новые проверки: вновь source env **источника**, затем на отдельном disposable namespace (команда печатает путь):
~~~sh
FILE=$(python -m experiments.postgres213.lab allocate "$AUDIT/source" --disposable | sed 's/^Environment file: //')
source "$FILE"
python -m alembic -c experiments/postgres213/alembic.ini upgrade head
TP213_LIVE=1 python -m experiments.postgres213.test_live

# Для каждого group обязательно отдельный пустой мигрированный namespace.
for GROUP in core api access; do
  FILE=$(python -m experiments.postgres213.lab allocate "$AUDIT/source" --disposable | sed 's/^Environment file: //')
  source "$FILE"
  python -m alembic -c experiments/postgres213/alembic.ini upgrade head
  BOOKING_CORE_TESTS=1 TP213_LIVE=1 python -m experiments.postgres213.migrated_core_checks --group "$GROUP"
done

FILE=$(python -m experiments.postgres213.lab allocate "$AUDIT/source" --disposable | sed 's/^Environment file: //')
source "$FILE"
# Оставить этот namespace ПУСТЫМ, cycle создаёт раннюю схему сам.
python -m experiments.postgres213.migration_checks --output "$AUDIT/cycle"
~~~

Старый набор: любой env нашего нового источника (в нём отдельный legacy migrator).
~~~sh
BOOKING_CORE_TESTS=1 BOOKING_PG_LIVE_TESTS=1 python -m unittest -v
python -m unittest discover -s experiments/calendar -t .
# Playwright в отдельном тестовом окружении, не в production requirements.
export BOOKING_CORE_PREVIEW=1 BOOKING_CORE_TESTS=1
CHROME="$HOME/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
for KIND in browser audit_browser access_browser; do
  python -m "scripts.check_booking_core_$KIND" --chrome "$CHROME" --output "$AUDIT/legacy-$KIND"
done
FILE=$(python -m experiments.postgres213.lab allocate "$AUDIT/source" --disposable | sed 's/^Environment file: //')
source "$FILE"
python -m alembic -c experiments/postgres213/alembic.ini upgrade head
python -m experiments.postgres213.migrated_browser --chrome "$CHROME" --output "$AUDIT/migrated-browser"
~~~

После успешных/неуспешных проверок штатно остановить, не удалять:
~~~sh
python -m experiments.postgres213.lab stop "$AUDIT/restore"
python -m experiments.postgres213.lab stop "$AUDIT/source"
~~~

Диагностика: проверять имя экземпляра и loopback порт, current/роль и marker, наличие extension через admin; при restart заново source обновлённый env. При ошибке ревизии сохранить логи, current, catalog и ACTUAL transaction state, не stamp и не выполнять произвольный DROP. Не выбирать пограничные сроки хранения или production provider. После принятия матрицы перенести frozen DDL в согласованную штатную историю отдельным PR, изменить SQLAlchemy metadata/проверки соответствия на утверждённые, подготовить мигратора и приложение с реальными секретами отдельно, заново протестировать новую пустую базу, backup/restore, auth, права, downgrade только в disposable, затем отдельное решение о закрытом пилоте. Не переносить старую SQLite.


## Итоговая проверка опубликованного кода, 30.12.2026

**Исходный SHA:** `e238a217474d812e32f541a67bc5df2fda652c6b`. [PR №10](https://github.com/EltsovAleksandr/max-booking_G/pull/10), отдельная ветка `feature/2.13-postgres-migrations`. Опубликованный и заново извлечённый code SHA [347f7b2b53d2bbc20adf4a8ff3531149bbe00525](https://github.com/EltsovAleksandr/max-booking_G/commit/347f7b2b53d2bbc20adf4a8ff3531149bbe00525), tree `4c38e1e56b720253eb3fda130837048b897193aa`. Итоговый SHA документационного коммита фиксируется PR и Git; код и тесты после прогона не меняются. Main при завершении `6a2d1242db282424624c299e248a405c41ec3b09`, новый CHANGE-057 только документы, изучен и учтён. Dry merge-tree exit 0, никакого merge, ни одна чужая запись не удалена.

| Фактическая проверка свежего checkout 347f7b2 | Результат |
|---|---|
| Новый source и новый независимый restore, PG17.12 | оба реально запущены; отдельные UUID/volume/pw и динамические loopback порты |
| upgrade p213_02, каталог | exit 0; FROZEN_BASELINE_MATCH 20, 146 columns, 96 constraints, 45 indexes |
| Исходные три дефекта | guest NULL 23502; DELETE profile 23503; primary=0 действительно accepted; исходное состояние восстановлено |
| populated upgrade head, повторное upgrade, current | exit 0, p213_07; HEAD CORE DELTA только ожидаемые изменения; 20/20 таблиц ранних данных одинаковы |
| Реальный PG restart | порт 65178→65210, marker пройден; v2 price 250000, 2 history и membership сохранились; повторно source верного env |
| Новая запись + отмена на head | source cancelled v3 + history; confirmed другая запись, guest, 10 code positions и синтетические security boundary rows |
| pg_dump/pg_restore во второй чистый экземпляр | exit 0; Alembic p213_07, 28 таблиц вкл. версию и 66 строк идентичны; 151 constraints/68 indexes/17 triggers/15 functions; все ACL и sequences совпали. Ровно 3 документированных эквивалентных CHECK casts, остальной catalog точный |
| Чтение через ядро restore под app | cancelled v3, 3 history, confirmed price, exact member; PG EXCLUDE 23P01; DDL 42501; 3 CHECK 23514, без новых записей |
| Запрет restore поверх источника и уже восстановленного target | оба exit 1 до pg_restore; target current p213_07 |
| Обычный набор | 170 найдено, 121 OK/49 live skipped |
| Полный существующий PG Live | 170/170, 0 skipped; 100 независимых backend PID, 1 успех/99 EXCLUDE (1,356 с), без пересечений |
| Календарный | 526/526, 0 skipped; **696/696 прежних** |
| Новые проверки | 24/24 (23 PG + 1 pure config), 0 skipped; 720 уникальных успешных проверок вместе с прежними |
| Те же прежние проверки на мигрированном контуре c app без DDL | 18 core +6 API +15 access =39/39 повторных, не новые уникальные; ещё 100 PID — 1/99 (1,987 с) |
| Реальные браузеры | 3/3 прежних + отдельный migrated basic =4/4, exit 0; Chrome 159, sandbox; обе схемы раздельно |
| Миграционный цикл | wrong-target/no-enable/offline/wrong-run/stamp — каждый exit 1; ранняя p213_03 exit 0; искусственная ошибка p213_04 exit 1; полный каталог/ACL и версия p213_03 неизменны; retry/repeat/head exit 0; без downgrade-флага exit 1; disposable downgrade base/re-upgrade exit 0; catalog+ACL точны |
| Защита недиспозабельной схемы | downgrade отказ даже с TP213_DISPOSABLE=1, current p213_07 остался |
| Чистота public | source booking_test 0, booking_dev 0; restore booking_test 0, booking_dev 0 |
| Остановка | первый source/restore и повторный опубликованный source/restore — четыре изолированных контейнера exited exit 0, все volumes и backup сохранены. Основной Mac checkout чист, SQLite/рабочие тома не затронуты |

Первый orchestration-прогон прервался после успешных 696 проверок из-за переменной shell `path` (в zsh это PATH); команды продолжены с нейтральным labdir, опубликованный код не менялся, все остальные испытания выполнены. Реальные синтетические данные и полные stdout/exit logs оставлены вне checkout на Mac; в Git только код, тесты, инструкции и агрегированные доказательства. Проверка секретов: реальные случайные passwords четырёх тестовых контейнеров не присутствуют в diff; dump/manifest/.env не коммитились. Существующий PR8/PR9 не изменяли, новые задачи после 2.13 не начинаем.

**Точка остановки:** [Draft PR №10](https://github.com/EltsovAleksandr/max-booking_G/pull/10) на независимом аудите Codex. Подготовленная схема — экспериментальная, а не утверждённая постоянная production schema. После согласования открытых вопросов владельцем/техническим руководителем решить состав первой постоянной ревизии и перенести frozen DDL отдельным этапом. Не начинать 2.14, deploy, настоящие входы/восстановление, автоматическое удаление или рассылки до отдельного поручения.
