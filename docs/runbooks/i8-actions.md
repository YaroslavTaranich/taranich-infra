# I8.2.1 · Проверка GitHub Actions перед публикацией

20.12.2026, около 16:05–16:06 UTC. Сверены SHA основных веток на GitHub, workflow этих ревизий и локальных кандидатов, настройки Actions, имена секретов, управляющие переменные, окружения, правила и очередь. Проверка только для чтения. Значения секретов и адрес назначения старого деплоя не проверялись. Запуски, публикации продуктов и доступ к VPS не выполнялись.

## Вывод

**Make Smeta сохраняет активный автоматический деплой.** Ветка main на GitHub ещё содержит старую схему. До устранения риска исключить прямые push и слияния в main этого продукта. Отсутствие MAKE_SMETA_PUBLISH не защищает старый workflow.

Во всех шести репозиториях Actions включены. GitHub сообщает protected=false для основных веток, доступных правил rulesets нет. Права GITHUB_TOKEN по умолчанию на чтение, отдельные задания запрашивают запись. Переменных Actions в проверенных репозиториях и окружениях нет. Выводы действуют для указанных SHA. Перед публикацией повторно проверить итоговый diff и настройки.

## Результаты по репозиториям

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

## Порядок следующего шага

1. По разрешению владельца временно отключить именно [Verify and deploy](https://github.com/YaroslavTaranich/make-smata/actions/workflows/deploy.yml) в Make Smeta. Сверить disabled_manually и очередь. При наличии незавершённой выкладки сначала установить её состояние.
2. Подготовить отдельную ветку и PR с изменениями до 6ab08f9. Не включать посторонние файлы. С отключённым workflow использовать локальные проверки. После согласованного слияния проверить deploy.yml в фактическом SHA main. Убедиться, что отсутствуют SSH, обращение к production и автоматическая публикация. Только затем отдельно согласовать включение обновлённого workflow.
3. Для 4stage проверить итог с актуальным master, оставить оба флага выключенными. До слияния согласовать публикацию Storybook либо временно остановить её.
4. Для Monino Tools сверить незавершённую операцию, сохранить отключённый deploy.yml, выпустить user через Release Please. Затем обновить привязку версии в корне, согласовать SHA и CalVer. Повторно проверить CI, теги и отсутствие операций с VPS.
5. Перед I8.3 пересчитать контрольные суммы Compose-дополнений и сверить разрешённые релизы. Публикацию в GHCR и доступ к рабочему серверу согласовывать отдельно.
