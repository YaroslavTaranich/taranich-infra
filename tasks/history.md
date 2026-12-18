# Журнал передачи работы

## 18.12.2026 — начало I1

План перенесён из make-smeta/tasks/infrastructure.md. Все девять этапов сохранены. Начальная документация, предварительный инвентарь и правила работы подготовлены локально. Публикации и изменений сервера не было.

| Репозиторий | Локальная ветка при переносе | HEAD | Примечание |
|---|---|---|---|
| make-smeta | main | 5c8a59b | В GitHub этот коммит опубликован в codex/4stage-integration. Изменения ссылок на infra локальные |
| 4stage | codex/lead-form-error-acceptance | e4d0d24 | Запушено вне master |
| monino-tools-nginx | release/1.1.2 | bade4ca | Версия локального дерева, состояние production уточнить |

Доказательства прежних проверок — [журнал интеграции](../../make-smeta/docs/4stage-integration.md) и [D8](../../make-smeta/docs/first-vps.md#репетиция-d8). После переключения образов обе заявки сохранились. Локальная проверка D7 включала восстановление трёх баз и медиа с имитацией WebDAV. Настоящий Яндекс Диск для новых продуктов ещё не проверен.

Для продолжения открыть [текущую задачу](todo.md). Общий аудит, настройка Ansible и стенд трёх продуктов ещё не реализованы.

## 18.12.2026 — завершение I1 локально

taranich-infra, main на c07ac04, изменения без коммита. Добавлен локальный origin для YaroslavTaranich/taranich-infra без fetch и push. Ветки и HEAD продуктов совпали с таблицей выше, user у Monino Tools на a85a415 (detached HEAD). В Make Smeta и Monino Tools уже были локальные изменения. Продуктовые файлы не менялись.

В platform, projects и ansible описаны границы служб и подготовка VPS. Сверены [инвентарь](../environments/production/inventory.md), сети, публикации портов и расписания. Добавлены scripts/infra, tests, [инструкция](../docs/runbooks/audit.md) и ссылки в README и environments/local.

macOS arm64, Python 3.9.6. Три теста unittest прошли, включая обе команды на четырёх примерах, ограничение удалённого контекста и фильтрацию вывода. На Docker Desktop (Engine 29.7.2, Compose 5.4.0) проверены status для docker и audit для content. На каждом стенде 8 healthy и storage running без healthcheck. На обоих неизвестен возраст копий двух продуктов. audit вернул 1. В песочнице часть sysctl и Engine недоступны, замеры выполнены с локальным доступом. Monino Tools проверен по конфигурации и синтетическому примеру. VPS, удалённые копии и GitHub не проверялись.

Следующий шаг — [I2, образ миграций 4stage](todo.md). Возврат серверных изменений не требуется.

## 18.12.2026 — подготовка I1 к публикации

По поручению владельца подготовлен первый push main в YaroslavTaranich/taranich-infra. До отправки git ls-remote не показал HEAD или refs/heads/main. Повторно прошли три теста unittest и git diff --check. В составе I1 нет workflow. Версию публикации сверять по git log и origin/main. Поручение относится только к infra. Следующий шаг — локальная работа над образом миграций в 4stage.
