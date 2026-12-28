# I8.3 · Точки запуска и блокировка операций

27.12.2026. Проверены локальные исходники и GitHub REST API только чтением. В семи репозиториях просмотрены определения Actions в 50 ветках, состояния workflow, последние запуски и очереди queued, waiting, pending, requested, in_progress. Срез не охватывает произвольные теги, внешние планировщики, личные команды операторов и фактическую конфигурацию Джино. VPS, GHCR и Яндекс Диск не опрашивались.

**Переход пока заблокирован.** Есть запрос production в очереди GitHub. Один и тот же файл блокировки для всех путей не подтверждён. Серверные расписания проверены позднее, см. итог ниже. [Отзыв SSH-доступа](i83-legacy-access.md) только подготовлен.

## GitHub

Файлы workflow основных веток сверены с локальными по Git blob SHA. Проверены также ветки с прежними вариантами SSH-деплоя.

| Репозиторий и ревизия | Ветки | Результат |
|---|---:|---|
| taranich-infra main 49871a4 | 10 | [select-release](../../.github/workflows/select-release.yml) вручную выбирает комплект на hosted runner, без SSH. |
| monino-tools-nginx main e893ca0 | 10 | [CI](https://github.com/YaroslavTaranich/monino-tools-nginx/blob/e893ca00a5345c6676a72dddcded73669a3dd47a/.github/workflows/ci.yml) проверяет и собирает на runner. Публикация отделена, SSH нет. |
| monino-tools-user master 6f99d66 | 11 | CI и Release Please активны. [Production operations](https://github.com/YaroslavTaranich/monino-tools-user/blob/6f99d66dcb3428f91befc5310692c0dc4718285a/.github/workflows/deploy.yml) отключён вручную. Содержит SSH, две записи cron и ручной запуск. |
| monino-tools-api master eda1299 | 4 | CI и Release Please без запуска на VPS. |
| monino-tools-admin master ecdde69 | 3 | Проверки и Release Please без запуска на VPS. |
| 4stage master c34e211 | 8 | Release активен без SSH. Storybook публикует GitHub Pages. В codex/lead-form-error-acceptance сохранился старый deploy с проверкой master и флагов. |
| make-smata main 5a0120f | 4 | deploy.yml отключён вручную, актуальный код без SSH. В codex/4stage-integration старый deploy с SSH при push в main или ручном запуске. |

При проверке переменных уровня репозиториев флаги MONINO_PUBLISH, FIRST_STAGE_PUBLISH, MAKE_SMETA_PUBLISH отсутствовали. Пакеты и внешние интеграции отдельно не проверялись. В API остались записи active для временных проверок прошлых этапов. В текущих основных ветках этих файлов нет. Не считать их отдельными работающими таймерами. Старые ветки и запуски нельзя использовать как проверенный путь выпуска. В восьми ветках User в старых вариантах deploy.yml есть глобальная очистка Docker. Она не входит в актуальный master.

### Единственный незавершённый запуск

[50639363046](https://github.com/YaroslavTaranich/monino-tools-user/actions/runs/50639363046) — workflow_dispatch от 20.12.2026 14:45:56 UTC, master на [a85a415](https://github.com/YaroslavTaranich/monino-tools-user/blob/a85a415cf7b1ec8b12cfdb633ed335b14b08b6ca/.github/workflows/deploy.yml), попытка 1. На момент проверки queued, conclusion отсутствует, 0 заданий и 0 ожидающих подтверждения окружений. По [инвентарю](../../environments/production/inventory.md) запрашивался backup. Ответ API не содержит исходных inputs. Исполнение или отмена не подтверждены.

Старая ветвь backup вызывает SSH, создание копии и загрузку с REMOTE_BACKUP_ROTATION_APPLY=yes. При выполнении возможна ротация по фактическому набору архивов. План от 20 декабря не гарантирует состав удаления сегодня. Команды prune находятся в других ветвях старого сценария. Повторный запуск, включение workflow и смена расписания до разрешения очереди исключены. Согласовать отдельно отмену именно этого запуска, затем проверить конечное состояние и отсутствие новых заданий. При неопределённом результате сохранить блокировку перехода.

## Расписания и ручные входы

| Вход | Что затрагивает | Обход или ограничение |
|---|---|---|
| User deploy.yml | Копия ежедневно 02:17 UTC (05:17 МСК), тест восстановления в воскресенье 03:17 UTC (06:17 МСК). Оба расписания отключены вместе с workflow. | Группа monino-tools-production ограничена GitHub. Ручные verify, deploy, rollback и cleanup используют старый monino-i2. Ветви backup, dry-run и проверки восстановления выбирают старый current или контроллер. Нет host.lock и проверки поколения I5. |
| [Таймер Make Smeta](https://github.com/YaroslavTaranich/make-smata/blob/5a0120f78149b7ade5bcf2711864453421b7b29e/deploy/backup/make-smeta-backup.timer) | Каждый день 03:00 МСК (00:00 UTC), Persistent=true. После пропуска возможен догоняющий запуск. Сервис от deploy, ограничение 2 часа. Установка на VPS неизвестна. | backup.sh run → capture.sh → WebDAV → ротация. Снимает Make Smeta и 4stage, включая базы и файлы. Нет I4 и общей остановки записи. Удаление зависит от REMOTE_BACKUP_ROTATION_APPLY. Запуск сервиса вручную также возможен при выключенном таймере. |
| Monino Tools release.py, deploy.sh, rollback.sh | verify, prepare, start-restored, register, adopt, deploy, rollback, recover, cleanup, резервирование и тесты восстановления | Host.lock занимает monino-i2/lock либо monino-tools-infra/lock. Отдельные файлы не исключают друг друга. В parallel scheduled допускает только локальный backup. Автоматической выгрузки кандидата на Диск здесь нет. |
| Monino Tools вне контроллера | bundle.py stage, create-backup.sh, upload/download, rotate, restore-backup.sh, test-remote-backup-restore.sh, ручные Compose и migration:up | Нет общего замка. Восстановление останавливает приложения и работает с данными. Прямые операции с WebDAV могут совпасть с ротацией. Три rebuild-скрипта текущей версии завершаются отказом. |
| 4stage deploy/release.sh и Make Smeta deploy/deploy.sh → release.py | Выпуск, возврат и вложенные копии. В production Compose обоих продуктов есть migrate как зависимость приложения. | У каждого свой каталог .deploy-lock. Прямые Compose, SQL, импорт, экспорт, capture и ротация не получают host.lock. Разнесение по времени не исключает гонку. |

## Что защищено в Infra

- [I4](../../scripts/operation.py) занимает неблокирующий flock в переданном корне. [I5](../../scripts/backup.py) берёт тот же замок при резервировании и смене владельца. [Восстановление](../../scripts/restore.py) также использует host_lock. Вложенные действия выполняются под уже взятым замком. Повторный захват даст Busy.
- После создания i5-owner.json старые задания I5 отклоняются по поколению. До инициализации допускается вызов без билета. Сторонние скрипты не читают этот файл. Переключение владельца не останавливает старые задания и не создаёт системный таймер.
- [Контроллер](../../scripts/monino_controller.py) и [локальная доставка](../../scripts/monino_delivery.py) используют host_lock(root). В модели root совмещает состояние Infra с корнем каталогов Monino. Если подставить /root, получится /root/host.lock. [Ansible](../../ansible/prepare.yml) готовит /var/lib/taranich/host.lock. Нужны отдельные параметры для каталога I4 и путей продукта. Прежняя репетиция проверяла один временный корень. На VPS существование двух замков не установлено.
- transition_lock проверяет pending кандидата. Общие I4/I5 проверяют свои маркеры и не видят напрямую monino-tools-infra/pending.json. После прерывания процесса flock освобождается, незавершённое переключение может остаться. Нужен отдельный отказ обычных операций до сверки состояния с разрешённым путём recover.
- [releases.py](../../scripts/releases.py) защищает локальный каталог выбора версий своим .lock. Это не разрешение на запуск операций хоста. Подготовка Ansible, прямые команды Docker, ручные работы с прокси и сервисами должны быть исключены из окна конкурирующих операций.

### Воспроизведение без VPS

Во временных каталогах Mac при удержании transition_lock смена владельца через backup.switch_owner с тем же корнем вернула Busy. При передаче I5 отдельного каталога модели /var/lib/taranich смена владельца прошла одновременно с удержанием замка в модели /root. Затем при общем корне и оставленном monino-tools-infra/pending.json вход через transition_lock был отклонён, а switch_owner прошёл. Доказан обход на смене владельца. Копирование, восстановление и выпуск не запускались.

## Условия допуска

1. Разрешить очередь 50639363046 без повторного запуска. Повторить проверку всех незавершённых Actions непосредственно перед окном.
2. Локально разделить каталог состояния I4 и корень Monino. Проверить на разных каталогах взаимное исключение доставки, backup, восстановления и выпуска, отказ при pending кандидата и безопасное восстановление. Не открывать доступ deploy к закрытому каталогу root ради замка.
3. После отдельного разрешения на чтение VPS сверить фактические unit-файлы и drop-in, enabled/active, пропущенные срабатывания, пользовательские и системные таймеры, cron всех владельцев, at, запущенные процессы, Compose и контейнерные планировщики. Сверить фактические версии скриптов, владельца расписания, маркеры и устройство/inode файла блокировки у всех участников без вывода секретов.
4. До изменений отдельно согласовать остановку старых источников, завершение активных задач и передачу расписания одному владельцу. Проверить пробную копию и восстановление, квитанцию, мониторинг свежести и отсутствие второго запуска. Не допускать автоматической ротации выбранной копии от 20 ноября до проверки её сохранности. Если неясно, кто пишет данные или архивы, переход не начинать.

## Попытки отмены 27.12.2026

Для [запуска 50639363046](https://github.com/YaroslavTaranich/monino-tools-user/actions/runs/50639363046) обычная и принудительная отмены вернули HTTP 409. Отмена на странице GitHub также отклонена. Повторное чтение API подтвердило queued, ноль заданий, попытка 1, workflow disabled_manually. Запуск не дублировали, историю не удаляли. До подтверждения конечного состояния сохранить запрет перехода. Оба локальных обхода устранены в [модели 0018](i83-schedule.md).

Черновик для GitHub Support, не отправлен.

> Please investigate and cancel the stuck GitHub Actions run https://github.com/YaroslavTaranich/monino-tools-user/actions/runs/50639363046 (Production operations #173, workflow_dispatch, master, a85a415, attempt 1). The API reports queued with zero jobs since 2026-12-20 14:45 UTC. Both cancel and force-cancel returned HTTP 409. Force-cancel says “Cannot cancel a workflow run that has not been queued yet.” The UI also reports “Failed to cancel workflow.” Please confirm a terminal cancelled state without running or rerunning the workflow, enabling it, or deleting its history. It targets production.

27.12.2026. В портале GitHub Support для YaroslavTaranich и GitHub.com указано Technical support not included. Категория Actions недоступна, Repository features ограничена Templates, Releases, Insights и Branches. Тикет не создан. [Условия поддержки](https://docs.github.com/en/support/contacting-github-support/creating-a-support-ticket). Публичное обращение в Community требует отдельного согласования. [Аудит расписаний Джино](../../environments/production/inventory.md) не снимает блокировку внешнего запуска.
