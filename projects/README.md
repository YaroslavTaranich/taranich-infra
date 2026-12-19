# Дополнения к продуктам

Каждый проект использует свой базовый Compose, затем compose.infra.yaml из этой папки. Базовые файлы остаются в репозиториях продуктов. В I3 проверяем их локальные версии. Для установки в I4 понадобятся комплекты выбранных релизов.

| Продукт | Сеть входа и имена для прокси | Что меняется |
|---|---|---|
| [Monino Tools](monino-tools-nginx/compose.infra.yaml) | edge-monino → monino-user:3000, monino-admin:80, monino-api:3000 | Убраны reverse-proxy, letsencrypt, регистрация доменов и фиксированное имя postgres. admin и user ждут готовности api. Только api делит app-network с PostgreSQL. pgAdmin исключён до отдельного решения о доступе |
| [4stage](first-stage/compose.infra.yaml) | edge-4stage → stage-proxy:8080 и stage-cms:3000 | Сохраняются внутренний Nginx и внешние сети продукта. Убрана сборка migrate, cms и web при установке |
| [Make Smeta](make-smeta/compose.infra.yaml) | edge-smeta → smeta-manager:3000 | Вместо дополнения compose.shared.yaml используем базовый Compose с дополнением infra. Убраны Caddy и его тома из модели. Directus остаётся внутри проекта |

EDGE_NETWORK передаётся отдельно каждому проекту. Внешнюю INTEGRATION_NETWORK делят только web, cms и manager. Запросы 4stage к Manager идут по адресу http://smeta-manager:3000. Перед подключением общего прокси сверить [схему](../ARCHITECTURE.md) и [проверку изоляции](../docs/runbooks/i3-networks.md).

Изменения действуют только при явном подключении дополнений. Не применять их к рабочим проектам. Удаление сервиса из модели не останавливает уже запущенный контейнер.
