# Инвентарь production

18.12.2026, локальные Git-деревья. Это описание конфигураций. На Джино по предыдущим сведениям работает Monino Tools. Запущенные версии и доступность портов по сети не проверены.

## Последние сведения из панели Джино

18.12.2026 — Ubuntu 24.04 LTS, 2 × 2 ГГц CPU, 4 ГБ RAM, 20 ГБ SSD, доступно 12,8 ГБ. Рассматривали 8 ГБ RAM и 50 ГБ SSD за 959 ₽/месяц. Тариф не меняли. Отдельный FirstVDS с Amnezia не участвует.

## Monino Tools · monino-tools-nginx

[Compose](../../../monino-tools-nginx/docker-compose.yml) на bade4ca. Все сервисы входят в app-network.

| Сервис | Вход и версия | Данные и доступ |
|---|---|---|
| reverse-proxy, letsencrypt | jwilder/nginx-proxy публикует TCP 80/443, jrcs/letsencrypt-nginx-proxy-companion обслуживает ACME. Теги не закреплены | У обоих Docker socket с ro и каталоги certs, vhost.d, html, acme.sh |
| user, admin, api | moninotools.ru → user:3000, admin.moninotools.ru → admin:80, api.moninotools.ru → api:3000 | Теги USER_VERSION, ADMIN_VERSION, API_VERSION по умолчанию development. У api том static-data |
| postgres | postgres:15, внутри 5432 | pgdata |
| pgadmin | dpage/pgadmin4 без тега, pgadmin.moninotools.ru и отдельная публикация TCP 5050 → 80 без ограничения адреса в Compose | Именованный том не объявлен |

[Workflow user](../../../monino-tools-nginx/user/.github/workflows/deploy.yml) на a85a415 задаёт ежедневную копию в 02:17 UTC и тест восстановления по воскресеньям в 03:17 UTC.

## 4stage · first-stage

[Compose](../../../4stage/compose.production.yaml) на e4d0d24. Публикаций на хост нет. Домены ещё не выбраны.

| Сервисы | Сети и вход | Версии и данные |
|---|---|---|
| proxy, web | SITE_DOMAIN → stage-proxy:8080 в edge → web:3000 в web_front. www перенаправляется на основной домен. web также в data и integration | Nginx по digest 7d7a15b8a280…, WEB_IMAGE |
| cms | CMS_DOMAIN → stage-cms:3000 в edge, также data, media, integration | CMS_IMAGE |
| db, db-init, migrate | data | PostgreSQL 16-alpine, db_data с payload и guard, CMS_MIGRATION_IMAGE для migrate |
| storage, storage-init | media | MinIO по digest 14cea493d9a3…, mc a7fe349ef4bd…, media_data |

db-init, storage-init и migrate одноразовые. Полные digest указаны в Compose.

## Make Smeta · make-smeta

[Compose](../../../make-smeta/compose.production.yaml) на 5c8a59b. Домен не выбран.

| Сервисы | Сети и вход | Версии и данные |
|---|---|---|
| caddy | frontend, TCP 80/443 и UDP 443 на хосте. Конфликт с reverse-proxy по TCP | caddy:2-alpine, caddy_data и caddy_config |
| manager | frontend, APP_DOMAIN → Basic Auth → manager:3000 | MANAGER_IMAGE |
| directus | frontend и backend, порт 8055 | directus/directus:12.3.1, directus_uploads и directus_extensions |
| postgres, одноразовый migrate | backend | postgres:16-alpine, postgres_data |

[Базовый Caddyfile](../../../make-smeta/deploy/Caddyfile) содержит маршрут DIRECTUS_DOMAIN. [Общий вариант](../../../make-smeta/deploy/Caddyfile.shared) исключает его и обслуживает домены 4stage. [Дополнение Compose](../../../make-smeta/deploy/compose.shared.yaml) подключает Caddy к edge и Manager к integration как smeta-manager:3000. Обе внешние сети задаются через EDGE_NETWORK и INTEGRATION_NETWORK. Их фактические имена неизвестны.

[Таймер D7](../../../make-smeta/deploy/backup/make-smeta-backup.timer) для двух продуктов запланирован ежедневно на 03:00 Europe/Moscow с догоняющим запуском. [Состав копии](../../../make-smeta/docs/backup.md) включает БД Make Smeta, uploads, payload, guard и объекты cms-media. Уточнить необходимость копирования extensions. Дампы перед релизом учитываются отдельно.

## Что подтвердить на I8

Прежняя попытка SSH с локальным ключом не прошла. Сверить архитектуру CPU, RAM, swap, диск и inode, версии Docker и образов, имена проектов, сетей и томов, привязки портов и firewall, доступ к socket и pgAdmin. Имена томов выше логические. Проверить активные расписания, последние успешные внешние копии, восстановление, запас места и аварийный доступ. [Целевая схема](../../ARCHITECTURE.md) пока не применена.
