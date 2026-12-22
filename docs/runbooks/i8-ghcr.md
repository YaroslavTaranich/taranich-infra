# I8.2.1 · Готовность GHCR и порядок публикации

Аудит 22.12.2026, GitHub API, анонимные запросы метаданных GHCR и локальные файлы. Ни один выпуск не запускался. Здесь описаны предлагаемые действия после согласования. Выкладка, миграции и доступ к Джино в них не входят.

## После аудита · 22.12.2026

Владелец выбрал [приватную публикацию семи образов](../decisions/0013-private-ghcr.md). Публичный пакет Manager исключён из новых выпусков. После слияния трёх PR сверены деревья Git и итоговый CI. Публикация пропущена во всех трёх случаях. Перед выпуском повторно сверить SHA, условия workflow и доступ GitHub Actions к каждому пакету.

## Проверенный состав

Префикс семи пакетов — `ghcr.io/yaroslavtaranich/`. Ссылки ведут на проверенные версии workflow.

| Источник | SHA, ветка | Пакеты | Что сейчас мешает |
|---|---|---|---|
| [Make Smeta](https://github.com/YaroslavTaranich/make-smata/blob/5a0120f78149b7ade5bcf2711864453421b7b29e/.github/workflows/deploy.yml) | 5a0120f, main | make-smeta-manager-private | Workflow отключён, MAKE_SMETA_PUBLISH отсутствует. |
| [4stage](https://github.com/YaroslavTaranich/4stage/blob/c34e211c26303e611c3115049403e9f84f4ed8cc/.github/workflows/release.yml) | c34e211, master | 4stage-web, 4stage-cms, 4stage-migrate | Проверить CMS_DOMAIN, флаг и наличие нового контракта Payload в main Infra. |
| [Monino Tools](https://github.com/YaroslavTaranich/monino-tools-nginx/blob/3f35e1cb5205c8346222e65c677731c8587ecba4/.github/workflows/ci.yml) | 3f35e1c, main | monino-tools-api, monino-tools-admin, monino-tools-user | Нет тега v1.2.0. Состав 2026.12.21.1. |

[Пакет Manager](https://github.com/YaroslavTaranich/make-smata/pkgs/container/make-smeta-manager) связан с make-smata, анонимный запрос списка тегов успешен. После аудита владелец исключил дальнейшую публикацию в этот пакет. [GitHub не позволяет вернуть публичный пакет в приватный режим](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility). Для новых выпусков продукт и Infra используют make-smeta-manager-private. Старые слои при этом останутся публичными. Проверить, что сборочный контекст и слои не содержат env, ключей и клиентских данных.

Для шести образов 4stage и Monino Tools анонимный запрос прав pull вернул 403. Список пакетов аккаунта через REST также вернул 403. Существование, видимость и права этих пакетов не установлены. Успешная сборка без push не проверяет запись в GHCR. До выпуска сверить Packages в аккаунте владельца. Для существующих пакетов проверить Manage Actions access и наследование прав. Для новых сначала согласовать видимость, после создания проверить фактическую привязку. Новые пакеты должны быть приватными.

## Настройки до первой публикации

1. Сверить [действующие правила](i8-github-protection.md) семи основных веток. Обязательные проверки включены для 4stage и корня Monino Tools. Для Make Smeta делать verify и image обязательными только при постоянно работающем CI.
2. Проверить подтверждение владельца в трёх ghcr-release и release-selection. Самоодобрение разрешено, административный обход отключён. Независимого второго проверяющего нет.
3. Перед созданием тега Monino Tools сверить правила v*, SHA компонентов и разрешение ghcr-release только для тегов v*. MONINO_PUBLISH задаётся на уровне репозитория.
4. Проверить ghcr-release для main Make Smeta и master 4stage. Убедиться, что публикация требует workflow_dispatch, защищённую ветку, publish=true, флаг репозитория и успешные проверки.
5. Оставить базовые права токена читающими. Для записи использовать [GITHUB_TOKEN продуктового workflow](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) с contents: read и packages: write. В существующих пакетах дать Write соответствующему репозиторию. Для всех трёх пакетов Monino Tools это monino-tools-nginx. Не выдавать запись установщику. Для последующего чтения приватных пакетов с VPS нужен отдельный доступ, например PAT classic с read:packages у учётной записи с доступом на чтение этих пакетов. Проверить pull по digest сначала в изоляции. Не хранить этот токен в Git или комплекте.
6. Проверить [контракт 4stage](../../projects/first-stage/contracts.json) для c34e211 в main Infra. В release-selection передать PRODUCT_ARTIFACTS_READ через секрет окружения с [Actions read](https://docs.github.com/en/rest/actions/artifacts) для make-smata, 4stage и monino-tools-nginx. Токен выбора не требует доступа к GHCR или VPS. I4_PRODUCTION_SELECTION оставить выключенной.
7. Срок хранения артефактов и журналов Actions во всех четырёх проектах 90 дней. Согласовать срок отката и отдельное долговременное хранение проверенных комплектов current и previous вместе с доступными digest. Удаление или истечение срока Actions-артефакта блокирует его повторный выбор. [Проверка Infra](i4-selection.md) не принимает внешнюю копию вместо исходного ID. До истечения срока предусмотреть новый утверждённый выпуск или отдельно разработать проверяемый путь восстановления. Не удалять образы, нужные для отката.

## Предлагаемая последовательность после разрешения

Публиковать по одному продукту. Порядок выбран для проверки цепочки сначала на одном образе, затем на связке с CMS и в конце на работающем Monino Tools. Порядок переключения трафика остаётся в I9. Перед каждым запуском сверить фактический SHA, отсутствие конкурирующих запусков и разрешённый ref. Флаги задавать только на время одного согласованного запуска. При любом исходе вернуть исходные настройки и проверить очередь.

1. **Make Smeta.** После слияния проверенного workflow, подтверждения доступа к make-smeta-manager-private и настройки защиты выполнить контрольный запуск с publish=false. Затем по разрешению MAKE_SMETA_PUBLISH=true и один workflow_dispatch на main с publish=true. Проверить Manager linux/amd64 и комплект make-smeta-SHA-run-attempt. Убрать флаг и вернуть согласованное состояние workflow.
2. **4stage.** После слияния и регистрации контракта итогового SHA задать CMS_DOMAIN=cms.4stage.ru без схемы. Провести контрольный запуск с publish=false. По разрешению FIRST_STAGE_PUBLISH=true и один workflow_dispatch release.yml на master с publish=true. Сверить три linux/amd64 digest, домен и first-stage-SHA-run-attempt. Не затрагивать Storybook.
3. **Monino Tools.** После отдельного разрешения создать защищённый v1.2.0 на проверенном main, сверить раскрытый SHA, VERSION и CI тега с пропущенным publish. Проверка предка main в workflow слабее проверки точного SHA. После отдельного разрешения задать MONINO_PUBLISH=true, запустить ci.yml на этом теге с publish=true и подтвердить ghcr-release. Проверить три ссылки по digest, linux/amd64, метки входов, версий и ревизий компонентов, включая повторно использованные inputs-образы. Артефакт monino-SHA-run-attempt, внутри monino.tar.gz. Версия для выбора 2026.12.21.1. Не включать Production operations.

Для каждого комплекта записать SHA, run ID, attempt, artifact ID, срок действия, digest образов, SHA-256 внутреннего tar.gz, конфигурации, схемы и Compose-дополнения. Проверить происхождение и содержимое независимо от приложенной суммы. Исключить служебные .dockerbuild. После ревью сначала проверить выбор target=local. При расхождении SHA, домена, платформы, прав или содержимого остановиться и не утверждать комплект. Частично опубликованные образы не считать выпуском. Отдельно проверить совместимость контроллера Monino Tools с edge-monino перед переключением.
