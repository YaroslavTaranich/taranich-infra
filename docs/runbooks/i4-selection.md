# I4 · Ручной выбор релиза

[Workflow](../../.github/workflows/select-release.yml) есть в main. До запуска требуется настройка защиты и окружения. Он только сверяет комплект, не меняет current/previous, не устанавливает приложения и не запускает продуктовые workflow. Обоснование в [решении 0003](../decisions/0003-artifact-selection.md).

## Что выбирает оператор

В защищённой main репозитория YaroslavTaranich/taranich-infra предусмотрен только ручной workflow_dispatch. Поле target выбирает каталог local или production. Оба режима выполняют проверку на GitHub runner. Поле project задаёт техническое имя. В version вводится точная утверждённая версия без префикса тега, URL или пути.

| project | version | Репозиторий владельца YaroslavTaranich и workflow | ZIP содержит |
|---|---|---|---|
| first-stage | SHA-run-attempt | 4stage, release.yml, master | first-stage-&lt;version&gt;.tar.gz с файлами от корня комплекта |
| make-smeta | SHA-run-attempt | make-smata, deploy.yml, main | make-smeta-&lt;version&gt;.tar.gz с каталогом версии и соседний файл .sha256 |
| monino-tools-nginx | RELEASE_VERSION вида YYYY.MM.DD.N | monino-tools-nginx, ci.yml, ручной выпуск vX.Y.Z по VERSION | monino.tar.gz с файлами от корня комплекта |

SHA означает 40 строчных шестнадцатеричных символов. Для всех трёх продуктов допускается только workflow_dispatch. Для Make Smeta принимается только `ghcr.io/yaroslavtaranich/make-smeta-manager-private@sha256:<64 lowercase hex>`. Историю прежнего публичного Manager обрабатывает продуктовый механизм возврата. Имя пакета не подтверждает приватность в реестре. Для Monino Tools проверяется имя ref, а защиту и тип тега обеспечивает продуктовый workflow. Имя артефакта состоит из префикса first-stage, make-smeta или monino и SHA-run-attempt через дефис.

## Каталог

В каталоге local зарегистрированы Make Smeta для запуска 51023076892, 4stage для запуска 51086562226 и Monino Tools для запуска 51229324554. Эти записи не разрешают выбор production. Для каждой версии нужна отдельная проверенная запись `environments/<target>/releases/<project>/<version>.json`. Создавать её после независимой сверки исходников, образов и комплекта. Использовать точную ревизию infra с нужным override. Поля JSON без дополнительных ключей перечислены ниже.

| Поле | Значение |
|---|---|
| target | local или production |
| manifest | Вложенный объект из [команды describe](i4-releases.md), без кавычек вокруг JSON |
| run_id, attempt, artifact_id | Три положительных целых числа из одной успешной сборки |
| archive_sha256 | 64 строчных hex-символа SHA-256 файла tar.gz внутри ZIP, полученные при ревью |

Не брать эталонную сумму из проверяемого ZIP без независимой сверки. В Git сохранять только запись. Не добавлять архивы, env или ключи. После подготовки записи можно локально сверить её без токена и сети, подставив точную версию из каталога.

```sh
TARGET=local PROJECT=make-smeta VERSION='<version>' python3 -B scripts/select_release.py plan
```

[Проверяющий шаг](../../scripts/select_release.py) повторяет plan, запрашивает через gh только указанные запуск и артефакт, проверяет происхождение, срок, архив и полное совпадение infra/v1. Лимит для ZIP, tar.gz и распакованного tar составляет 16 МиБ на каждый, не более 1024 элементов tar. Файлы проходят проверку имён, ссылки отклоняются, код из комплекта не исполняется. В итог попадают выбранные идентификаторы и отпечаток конфигурации. При отказе проверить запись, доступ и срок хранения. Не подставлять latest или другой ID без нового ревью.

## Доступы перед будущим включением

- Настроить защиту main и обязательное ревью изменений. Для отдельного GitHub Environment release-selection разрешить только main, назначить проверяющего. Проверить закреплённый SHA checkout. Встроенный токен получает только contents read в infra, checkout не сохраняет учётные данные.
- Оставить I4_PRODUCTION_SELECTION выключенной до отдельного согласования.

### Установка GitHub App

1. В [настройках владельца](https://github.com/settings/apps/new) зарегистрировать приватное приложение с уникальным именем, например YaroslavTaranich Infra Artifacts. Homepage URL — https://github.com/YaroslavTaranich/taranich-infra. Отключить Active в Webhook. Callback, авторизацию пользователей и подписки на события оставить пустыми. Выбрать Only on this account.
2. В Repository permissions задать Actions → Read-only, оставить автоматический Metadata read. Не выдавать другие права. Через Install App выбрать Only select repositories и только 4stage, make-smata, monino-tools-nginx.
3. В taranich-infra → Settings → Environments → release-selection указать Client ID приложения в переменной ARTIFACT_APP_CLIENT_ID. В приложении создать приватный ключ. Сохранить полный многострочный PEM с заголовком и окончанием в секрете окружения ARTIFACT_APP_PRIVATE_KEY. Не передавать файл в чат или репозиторий. После сохранения убрать скачанную копию из загрузок, резервную копию хранить только в защищённом хранилище.
4. Сверить установку и имена настроек без вывода значений. После слияния workflow и появления одобренной записи выполнить отдельно согласованный выбор local. Проверить соответствие run ID, artifact ID и SHA, успешный отзыв временного токена в конце задания. До этого реальный доступ остаётся неподтверждённым. См. [порядок замены ключа](../decisions/0014-artifact-app.md).

- Публикация образов остаётся в продуктах с правами записи собственных пакетов. Будущему установщику достаточно чтения нужных пакетов GHCR и ограниченной серверной команды. Реальные права и секреты здесь не проверялись.
- Все три продукта поддерживают упаковку. Условия публикации и ограничения описаны в [аудите GHCR](i8-ghcr.md). Контракт 4stage должен присутствовать в выбранном коммите Infra. До согласованного переключения сохранить действующий вход Monino Tools.

## Проверка без GitHub

```sh
python3 -B -m unittest discover -s tests
python3 -B tests/rehearse_i4.py
actionlint -shellcheck="" .github/workflows/select-release.yml
```

[Тесты](../../tests/test_selection.py) используют ответы в памяти. Для разбора YAML нужен Ruby с YAML, для репетиции нужны [локальные репозитории](i4-releases.md). Реальные ответы API, доступность digest в GHCR, параметры окружений и состояние VPS требуют отдельной проверки.
