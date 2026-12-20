# Taranich Infra

Здесь координируем эксплуатацию Monino Tools, 4stage и Make Smeta. Локальный аудит доступен без SSH. Рабочий Monino Tools продолжает обслуживаться существующими скриптами.

## Начало работы

1. Прочитать [правила](AGENTS.md) и [текущий этап](tasks/todo.md).
2. Найти задачу в [плане I1–I9](tasks/plan.md). Сверить [архитектуру](ARCHITECTURE.md) и [принятые решения](docs/decisions/0001-ownership.md).
3. Проверить состояние нужного репозитория. После работы обновить [сводку для следующего чата](docs/runbooks/handoff.md).

Для быстрого старта вставь в новый чат следующий текст.

> Продолжаем Taranich Infra. Прочитай AGENTS.md и tasks/todo.md, сверь текущий этап с tasks/plan.md и фактическим Git. Продолжи с первого незавершённого пункта текущего этапа. Работаем локально, без публикации, изменения VPS, тарифа, DNS и запуска production workflow.

## Рабочая область

Держим рядом каталоги `taranich-infra`, `make-smeta`, `4stage` и `monino-tools-nginx`. Межрепозиторные ссылки рассчитаны на такое расположение. Для чтения плана достаточно этого репозитория. Если соседней папки нет, доступные сведения о ней отражены в [инвентаре](environments/production/inventory.md).

## Проверка I1

Из корня выполните `./scripts/infra audit --fixture healthy` с Python 3.9+. [Команды, пороги и примеры отказов](docs/runbooks/audit.md).

[Общие службы](platform/README.md) · [Продукты](projects/README.md) · [Роли Ansible](ansible/README.md)

[Локальные стенды](environments/local/README.md) · [История этапов](tasks/history.md)

## Выбор релизов I4

[Локальная проверка манифестов и истории версий](docs/runbooks/i4-releases.md) · [Решение о формате infra/v1](docs/decisions/0002-release-selection.md)

[Ручной выбор через GitHub Actions и локальные проверки](docs/runbooks/i4-selection.md)

[Локальная репетиция серверной операции и разбор отказов](docs/runbooks/i4-operation.md)

## Резервирование I5

[Локальный WebDAV, шифрование и проверка трёх архивов](docs/runbooks/i5-backups.md) · [Решение о составе комплекта](docs/decisions/0005-backup-sets.md) · [Сроки хранения и лимиты места](docs/decisions/0006-backup-retention.md)

[Передача расписания и автономное восстановление каждого продукта](docs/runbooks/i5-restore.md)

## Наблюдение I6

[Локальные проверки без создания заявок](docs/runbooks/i6-checks.md) · [Принципы проверки интеграции](docs/decisions/0008-read-only-checks.md)

[Панель мониторинга, история и просмотр через туннель](docs/runbooks/i6-panel.md) · [Локальная архитектура I6.2](docs/decisions/0010-local-monitor.md)

[Репетиция отказов и действия оператора по 39 сигналам](docs/runbooks/i6-incidents.md)

## Совместная репетиция I7

[Чистый стенд трёх продуктов, проверка файлов, форм и комплектов](docs/runbooks/i7-joint.md)

[Независимое обновление, остановка и откат продуктов с измерениями](docs/runbooks/i7-cycle.md)

[Ресурсы, выбор тарифа, нехватка места и восстановление с нуля](docs/runbooks/i7-capacity.md)

## Подготовка VPS I8

[Порядок аудита Джино после разрешения владельца](docs/runbooks/i8-audit.md)

[Локальная репетиция ролей Ansible для Ubuntu](ansible/README.md)
