# Предварительный инвентарь production

Срез контекста на 18.12.2026. Документ для планирования, не исполняемый inventory. Измерения не обновляются автоматически.

## Наблюдения

Панель Джино показывала Ubuntu 24.04 LTS, 2 × 2 ГГц CPU, 4 ГБ RAM, 20 ГБ SSD, доступно 12,8 ГБ. Рассматривали 8 ГБ RAM и 50 ГБ SSD за 959 ₽/месяц. Тариф не меняли. Отдельный FirstVDS с Amnezia не участвует в текущем плане.

## Сведения из конфигураций

| Продукт | Вход и сети | Постоянные данные | Резервирование |
|---|---|---|---|
| Monino Tools | nginx-proxy и ACME, TCP 80/443, app-network. moninotools.ru, api и admin. Проверить pgadmin и порт 5050 | PostgreSQL 15, pgdata, static-data, каталоги сертификатов | GitHub Actions в user, 02:17 UTC ежедневно, тест восстановления по воскресеньям 03:17 UTC |
| 4stage | Техническое имя first-stage. Внутренний Nginx и Payload, edge и integration. Публичные домены не выбраны | PostgreSQL 16, базы payload и guard, db_data, MinIO media_data | В составе копии D7 и дампы перед релизом |
| Make Smeta | Caddy 80/443 TCP и 443 UDP, Basic Auth, общий режим закрывает Directus. Домен не выбран | PostgreSQL 16, postgres_data, directus_uploads, directus_extensions | Подготовлен таймер D7 на 03:00 по Москве. Внешний запуск не подтверждён. Проверить необходимость копирования extensions |

В production из этих трёх подтверждён Monino Tools. Имена томов в таблице логические. Источники — [Monino Compose](../../../monino-tools-nginx/docker-compose.yml), [Monino workflow](../../../monino-tools-nginx/user/.github/workflows/deploy.yml), [4stage Compose](../../../4stage/compose.production.yaml), [Make Smeta Compose](../../../make-smeta/compose.production.yaml).

## Что проверить до изменений

Доступ по SSH с локальным ключом не прошёл. Сверить текущие версии, архитектуру CPU, фактические публикации портов, владельцев сетей, точки монтирования, использование диска и swap, последние успешные копии, наличие места для восстановления и способ аварийного доступа. Сверить расписания с часовым поясом. Не считать объявленный Compose доказательством запущенной конфигурации.
