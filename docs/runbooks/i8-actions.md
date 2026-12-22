# I8.2.1 · Проверка GitHub Actions перед публикацией

## Контрольный CI Make Smeta и сверка 22.12.2026

По согласованию владельца проведён один [workflow_dispatch](https://github.com/YaroslavTaranich/make-smata/actions/runs/50971569481) на main e81a23152a2751d2737d3b6f74b8e9dada9ce972. До включения проверены blob 065253a6c1b75051144d12ded18368326a024327, отсутствие открытых PR, переменных репозитория и незавершённых запусков. Verify проверил резервирование, локальный WebDAV, комплект релиза, форматирование, ESLint, тесты и сборку. Image прошёл с PUBLISH=false и push=false. В команде Buildx нет --push. Вход в GHCR, упаковка и загрузка комплекта пропущены. Сохранён только служебный отчёт .dockerbuild. После проверки workflow 346805643 снова disabled_manually, очередь пуста.

Сверены основные ветки 4stage 580d69c, Make Smeta e81a231 и Monino Tools 3f35e1c. Контрольные суммы SHA-256 файлов из рабочей копии Infra приведены ниже. При выборе релиза пересчитать их для фактической ревизии.

- projects/first-stage/compose.infra.yaml — bf8ddffbbd12566026b236acf86a1f74afce5cc3b3dac28d86846bf9b57f6406
- projects/make-smeta/compose.infra.yaml — cf04d4f8fdae4c3614cfea78eb78c1e18680a999b6a539c44bcc6207f95425b1
- projects/monino-tools-nginx/compose.infra.yaml — 6a61477a6594d720bd58bb024b23071c5f3fec622062aae7558d0cb11ac9f31e

## Слияние 4stage 21.12.2026

[PR №8](https://github.com/YaroslavTaranich/4stage/pull/8) объединён в master 21.12.2026 в 05:56:32 UTC с разрешения владельца. [Коммит слияния](https://github.com/YaroslavTaranich/4stage/commit/580d69cabcaab0eeaa5ea4dd914b8b77207e993a) имеет родителей e25e39f и df1c635. Дерево f336c82038fc1c329e3241cd8e85b222b4742122 совпадает с проверенным PR.

[Storybook на push](https://github.com/YaroslavTaranich/4stage/actions/runs/50739027870) прошёл build и deploy. GitHub Pages подтвердил публикацию 8718756656 именно для 580d69c. [Storybook](https://yaroslavtaranich.github.io/4stage/) и [каталог](https://yaroslavtaranich.github.io/4stage/index.json) вернули HTTP 200. На момент проверки в каталоге 58 записей.

[4stage release на push](https://github.com/YaroslavTaranich/4stage/actions/runs/50739027954) завершился успешно. Прошли verify и images для web, cms и cms-source (миграции) на linux/amd64. Вход в GHCR, упаковка и загрузка релизного архива пропущены. Образы не опубликованы.

[Контракт Infra](../../projects/first-stage/contracts.json) дополнен для итогового SHA. Сверены отправка заявок и чтение комплектов. Сохранились API 4stage-page-leads-v1 и отпечаток пяти исходных файлов архива. Изменился отпечаток пяти файлов миграций Payload, включая 20261221_003606_upgrade_payload. Предыдущий контракт f9bf4c7 сохранён. Автоматический переход между этими схемами запрещён. Для обновления существующей БД требуется отдельный план миграции. Добавление контракта не разрешает выкладку.

## Повторная проверка 4stage 21.12.2026 около 05:50 UTC

[PR №8](https://github.com/YaroslavTaranich/4stage/pull/8) открыт для ревью, draft=false, mergeable_state=clean. Повторная [проверка GitGuardian](https://github.com/YaroslavTaranich/4stage/runs/156560902351) на том же df1c635 завершилась успешно с сообщением No secrets detected. Статус GitHub не раскрывает классификацию каждого из двух прежних совпадений. Новых изменений кода после предыдущей приёмки нет.

Проверены результаты verify, включая аудит зависимостей, images и build Storybook. Все успешны. Публикация в GHCR и развёртывание Pages в PR пропущены. Оба workflow активны, переменные Actions репозитория отсутствуют. Технический блокер снят. В master пока e25e39f. После согласования слияния с возможным обновлением Pages сверить итоговый SHA, статусы push и контракт Payload. Разрешение на выпуск этим не выдаётся.

## Приёмка 4stage 21.12.2026 около 05:07–05:15 UTC

[PR №8](https://github.com/YaroslavTaranich/4stage/pull/8) открыт как черновик, ветка codex/i8-release-sync на df1c635c22a0d47368ef2262d7bfd53505a6689b. Проверенный master e25e39f входит в ветку. GitHub сообщил mergeable=true и mergeable_state=unstable. Слияние не выполнялось.

- [4stage release](https://github.com/YaroslavTaranich/4stage/actions/runs/50711758180) прошёл verify и images, включая Audit production dependencies, проверки Payload, заявок и сборку трёх образов linux/amd64. Вход в GHCR, упаковка и загрузка комплекта пропущены. В release.yml нет SSH и прямой выкладки. Публикация требует ручного запуска на master и FIRST_STAGE_PUBLISH=true. Переменные Actions не заданы.
- [Storybook](https://github.com/YaroslavTaranich/4stage/actions/runs/50711758117) собран, deploy пропущен. Workflow не менялся, слияние в master может обновить Pages.
- [GitGuardian Security Checks](https://github.com/YaroslavTaranich/4stage/runs/156483603372) завершился с failure. Два совпадения Generic Password относятся к compose.production.yaml в 43af7d6. Файл не менялся до df1c635. В трёх URL на строках 5, 94 и 138 пароли передаются обязательными переменными CMS_PASSWORD и GUARD_PASSWORD. В проверенных полях паролей открытых значений не найдено. В GitHub нет построчных аннотаций. До согласования слияния сверить обе находки в GitGuardian, зафиксировать решение по каждой и перепроверить последний SHA. Защиту не отключать.
- Локально прошли scripts/test-release.sh с имитацией Docker, проверка трёх моделей Compose и проверка ZIP через select_release.check_bundle с синтетическими digest и временным контрактом. Домен сборки cms.4stage.ru. Рабочий [каталог контрактов](../../projects/first-stage/contracts.json) корректно блокирует неизвестный SHA. В PR появилась миграция Payload 20261221_003606_upgrade_payload. После merge проверить API и миграции на фактическом SHA master и рассчитать новый контракт. Разрешения на выпуск не выдавались.

## Состояние на 21.12.2026 после слияния Make Smeta

**Автоматический SSH-деплой Make Smeta из текущего main удалён.** Синхронизация продукта принята. Первый запуск CI остаётся отдельной проверкой. Ниже сохранён исходный аудит для сравнения.

### Make Smeta

[PR №1](https://github.com/YaroslavTaranich/make-smata/pull/1) из codex/i8-release-sync объединён 20.12.2026 в 23:59:51 UTC. На GitHub main указывает на [e81a23152a2751d2737d3b6f74b8e9dada9ce972](https://github.com/YaroslavTaranich/make-smata/commit/e81a23152a2751d2737d3b6f74b8e9dada9ce972). Подтверждены родители 9a59641 и 6ab08f9, все три коммита 261c3fc, 5c8a59b и 6ab08f9 сохранены. Дерево ce6c6737538e1fb30e86aecd75840a766fe75248 совпало с локальным HEAD ветки PR. Локальная ссылка origin/main при приёмке ещё указывала на 9a59641. Состояние основной ветки сверено напрямую с GitHub.

- [Verify and package](https://github.com/YaroslavTaranich/make-smata/blob/e81a23152a2751d2737d3b6f74b8e9dada9ce972/.github/workflows/deploy.yml), ID 346805643, disabled_manually. Actions репозитория разрешены. Запусков на итоговом SHA и заданий queued, in_progress, waiting, pending, requested нет.
- Blob deploy.yml на GitHub и локально совпадает, 065253a6c1b75051144d12ded18368326a024327. Остаются verify и image. Нет задания deploy, SSH, SCP или привязки к production. Публикация образа и архива требует main, события вне PR и MAKE_SMETA_PUBLISH=true.
- Переменных Actions репозитория и production нет. Имена пяти секретов production сохранены, значения не проверялись. main не защищён, обязательного одобрения production нет. Не перезапускать старый Verify and deploy по историческому SHA. Судьбу секретов согласовать отдельно.
- При приёмке [дополнение Compose](../../projects/make-smeta/compose.infra.yaml) на infra 4b8197b имеет SHA-256 cf04d4f8fdae4c3614cfea78eb78c1e18680a999b6a539c44bcc6207f95425b1. Перед выбором релиза пересчитать.

### Когда и как проверить CI Make Smeta

Проверку можно провести сразу после отдельного разрешения владельца, до первого выпуска в GHCR на I8.3. Она не зависит от слияния 4stage. До разрешения оставить workflow отключённым.

1. Выбрать время без других изменений main и PR. Повторно сверить SHA main, blob workflow, пустую очередь и отсутствие MAKE_SMETA_PUBLISH. При изменении версии повторить аудит. Учесть, что после включения действуют также push и pull_request.
2. После разрешения включить только workflow 346805643 и выполнить один workflow_dispatch на main. Не менять переменные и секреты, не использовать повтор старого запуска. Сверить head_sha нового запуска.
3. Проверить успех verify и сборки image. Проверить фактическое значение push=false и пропуск входа в GHCR, упаковки и выгрузки релизного архива. В задании image есть packages: write и кеш Buildx. Отсутствие релизной публикации не исключает служебные артефакты сборки.
4. При разовом разрешении вернуть disabled_manually после проверки, в том числе при ошибке. Сверить очередь и записать ID, SHA и результат. Оставлять workflow активным постоянно только по отдельному решению.

### Предыдущая сверка 4stage и Monino Tools около 00:32 UTC

[Черновик 4stage №8](https://github.com/YaroslavTaranich/4stage/pull/8) на 366efa2 включает master e25e39f. [Storybook](https://github.com/YaroslavTaranich/4stage/actions/runs/50699023850) собран, deploy пропущен. В [4stage release](https://github.com/YaroslavTaranich/4stage/actions/runs/50699023833) verify остановился на Audit production dependencies, images пропущено. Уточнить причину в продуктовом чате и проверить новый SHA до слияния. В этом кандидате нет SSH, публикация требует workflow_dispatch на master и FIRST_STAGE_PUBLISH=true. Переменная отсутствует. Слияние в master по-прежнему может обновить GitHub Pages.

У Monino Tools основных изменений на GitHub нет. API v2.0.0 на eda1299 и admin v1.0.3 на ecdde69 совпадают с gitlink локального корня c1bee77. Корень main v1.1.2 на 0d6c094. User master v2.1.0 на a85a415 отличается от локального d3a3a02. Локальная validate-release.sh прошла, проверка с имитацией тега v1.2.0 ожидаемо отклонила невыпущенный user. Тег не создавался. После отдельного разрешения сначала выпустить user через Release Please, затем обновить gitlink, версию, SHA и CalVer корня и повторить проверку. Учитывать расхождение с main.

CI корня и CI компонентов активны, Release Please активен у трёх компонентов. Production operations в user остаётся disabled_manually. [Старый запрос backup](https://github.com/YaroslavTaranich/monino-tools-user/actions/runs/50639363046) всё ещё queued. Не дублировать и не включать workflow. Перед работами на VPS повторить проверку очереди.

## Первоначальный аудит 20.12.2026

20.12.2026, около 16:05–16:06 UTC. Сверены SHA основных веток на GitHub, workflow этих ревизий и локальных кандидатов, настройки Actions, имена секретов, управляющие переменные, окружения, правила и очередь. Проверка только для чтения. Значения секретов и адрес назначения старого деплоя не проверялись. Запуски, публикации продуктов и доступ к VPS не выполнялись.

### Вывод на 20.12 до слияния

**Make Smeta сохраняет активный автоматический деплой.** Ветка main на GitHub ещё содержит старую схему. До устранения риска исключить прямые push и слияния в main этого продукта. Отсутствие MAKE_SMETA_PUBLISH не защищает старый workflow.

Во всех шести репозиториях Actions включены. GitHub сообщает protected=false для основных веток, доступных правил rulesets нет. Права GITHUB_TOKEN по умолчанию на чтение, отдельные задания запрашивают запись. Переменных Actions в проверенных репозиториях и окружениях нет. Выводы действуют для указанных SHA. Перед публикацией повторно проверить итоговый diff и настройки.

### Результаты первоначального аудита

| Продукт и версия GitHub | Что запускается | Локальные отличия и ограничения |
|---|---|---|
| [Make Smeta · make-smata main 9a59641](https://github.com/YaroslavTaranich/make-smata/blob/9a59641e37a7cdf460705e62282b069ee1c3ecf2/.github/workflows/deploy.yml) | Активный Verify and deploy по push в main и вручную. После verify публикует образ и через SCP и SSH вызывает deploy.sh. В production пять секретов для подключения, нет одобрения и ограничения веток. [Предыдущий запуск](https://github.com/YaroslavTaranich/make-smata/actions/runs/33431454943) прошёл все три задания, включая deploy. | В 6ab08f9 удалён доступ к VPS. Публикация требует main, события вне PR и MAKE_SMETA_PUBLISH=true. Локально три коммита сверх main и отдельные незакоммиченные файлы. |
| [4stage · master e25e39f](https://github.com/YaroslavTaranich/4stage/blob/e25e39f2486b599f6c33d1c6b089c204f9f966d3/.github/workflows/storybook.yml) | В master активен Storybook. PR запускает проверки. Push в master и ручной запуск с основной ветки могут обновить GitHub Pages. У github-pages ограничение на master. | В [рабочей ветке](https://github.com/YaroslavTaranich/4stage/blob/e4d0d24d3f6269f40559b6cb9a30f14b0e813e39/.github/workflows/release.yml) и локальном f9bf4c7 есть release.yml. Для GHCR нужен FIRST_STAGE_PUBLISH=true, для SSH также FIRST_STAGE_DEPLOY=true. Обе проверки требуют master и событие вне PR. Ветки разошлись, сохранить актуальный Storybook. |
| [Monino Tools · nginx main 0d6c094](https://github.com/YaroslavTaranich/monino-tools-nginx/blob/0d6c094a00d4d29d4ab33f4244a3af58388ab3c0/.github/workflows/ci.yml) | CI для main, PR в main и тегов v*. Проверки и локальные сборки на runner. | В c1bee77 для GHCR нужны ручной запуск, publish=true, защищённый тег и MONINO_PUBLISH=true. Окружение ghcr-release пока отсутствует. Перед выпуском настроить защиту тега и сверить gitlink user. |
| [Monino Tools · user master a85a415](https://github.com/YaroslavTaranich/monino-tools-user/blob/a85a415cf7b1ec8b12cfdb633ed335b14b08b6ca/.github/workflows/deploy.yml) | CI и Release Please активны. Production operations отключён вручную. В нём расписание копий и тестов восстановления, ручные операции по SSH, нет триггера push. | В d3a3a02 меняется сценарий операций. Не включать до отдельного решения. Секреты VPS присутствуют на уровне репозитория. У Production нет обязательного одобрения. |
| [Monino Tools · API master eda1299](https://github.com/YaroslavTaranich/monino-tools-api/tree/eda129979926b3679e51774b28d38f4f0d984738/.github/workflows) | CI и Release Please активны, автовыкладки на VPS в workflow нет. | Локальный HEAD совпадает. |
| [Monino Tools · admin master ecdde69](https://github.com/YaroslavTaranich/monino-tools-admin/tree/ecdde69d0db63470debaa107a587c951ad40eecc/.github/workflows) | CI и Release Please активны, автовыкладки на VPS в workflow нет. | Локальный HEAD совпадает. Сохранились имена трёх VPS-секретов. Проверить необходимость отдельно, не удалять в рамках аудита. |

В user, API и admin Release Please реагирует на push в master и может создавать релизные PR и релизы. У всех трёх разрешено создание PR через Actions. CI работает на PR в master, push в master и теги v*. Публикация Storybook и создание релизов требуют отдельного учёта даже при закрытом доступе к VPS.

В очереди остался один [запрос резервирования Monino Tools](https://github.com/YaroslavTaranich/monino-tools-user/actions/runs/50639363046) со статусом queued. Он был отправлен ранее и может затронуть VPS и архивы. Отключение workflow не подтверждает отмену запроса. Не запускать второй раз. Других queued, in_progress, waiting, pending или requested на момент проверки не найдено.

### Первоначальный порядок действий от 20.12

1. По разрешению владельца временно отключить именно [Verify and deploy](https://github.com/YaroslavTaranich/make-smata/actions/workflows/deploy.yml) в Make Smeta. Сверить disabled_manually и очередь. При наличии незавершённой выкладки сначала установить её состояние.
2. Подготовить отдельную ветку и PR с изменениями до 6ab08f9. Не включать посторонние файлы. С отключённым workflow использовать локальные проверки. После согласованного слияния проверить deploy.yml в фактическом SHA main. Убедиться, что отсутствуют SSH, обращение к production и автоматическая публикация. Только затем отдельно согласовать включение обновлённого workflow.
3. Для 4stage проверить итог с актуальным master, оставить оба флага выключенными. До слияния согласовать публикацию Storybook либо временно остановить её.
4. Для Monino Tools сверить незавершённую операцию, сохранить отключённый deploy.yml, выпустить user через Release Please. Затем обновить привязку версии в корне, согласовать SHA и CalVer. Повторно проверить CI, теги и отсутствие операций с VPS.
5. Перед I8.3 пересчитать контрольные суммы Compose-дополнений и сверить разрешённые релизы. Публикацию в GHCR и доступ к рабочему серверу согласовывать отдельно.
