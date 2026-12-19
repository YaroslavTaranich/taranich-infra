# I3 · Сети без общего входа

Запускать из taranich-infra. Нужны Python 3.9+, Docker Compose с поддержкой !reset и !override и соседние деревья [Monino Tools](../../../monino-tools-nginx/docker-compose.yml), [4stage](../../../4stage/compose.production.yaml) и [Make Smeta](../../../make-smeta/compose.production.yaml). Проверенная версия Compose — 5.4.0.

## Проверка моделей без запуска контейнеров

```sh
./scripts/i3 config
python3 -m unittest discover -s tests -v
```

[Сценарий](../../scripts/i3) собирает модель из базового файла продукта, [дополнения infra](../../projects/README.md) и локального слоя для [Monino Tools](../../environments/local/monino.yaml), [4stage](../../environments/local/stage.yaml) и [Make Smeta](../../environments/local/smeta.yaml). Параметры теста генерируются в памяти, чтение .env отключено. Команда выводит только префикс и имена сервисов. Ожидаются три строки OK. Не запускайте эти слои вручную через up. В режиме test сценарий отдельно добавляет SQL и конфигурацию Nginx до запуска.

## Репетиция на одноразовых данных

Использовать локальный Docker Desktop с Unix socket, без DOCKER_HOST, DOCKER_CONTEXT и DOCKER_TLS_VERIFY. Сначала проверить контекст, место и занятые имена. Каждый запуск выбирает новый префикс ti3- с 12 случайными шестнадцатеричными знаками. Все четыре сети создаются с --internal. Никаких публикаций портов, загрузок образов или монтирования каталогов хоста. Значение 38443 в SITE_URL требуется проверке тестового наполнения 4stage. Этот порт на хосте не открывается.

Тест предполагает локальный кеш linux/arm64. Потребуются postgres:15, postgres:16-alpine, directus/directus:12.3.1, MinIO, mc и Nginx по digest из 4stage. Для приложений использованы образы локальных репетиций D и I2.

| Продукт | Образы |
|---|---|
| Monino Tools | Для нового префикса monino-i2-… нужны три образа с окончаниями -api:a, -admin:a, -user:a |
| 4stage | local-4stage-i2:after-arm64, local-d123/cms:test, local-d123/web:test, local-d123/fixture:test |
| Make Smeta | local-d123/manager:test |

Если нет тестовых образов Monino Tools, использовать [локальную сборку I2](../../../monino-tools-nginx/docs/i2-release.md). При наличии зависимостей и базовых образов в кеше можно выполнить из taranich-infra в Bash

```bash
set -eu
prefix="monino-i2-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
work=$(mktemp -d)
(
  cd ../monino-tools-nginx
  bash tests/offline-build.sh "$work/build"
  bash tests/offline-images.sh "$work/build" "$prefix"
)
./scripts/i3 test --images "$prefix"
```

При повторе с готовыми образами достаточно последней команды с тем же префиксом. Подготовка образов оставляет временный каталог сборки и локальные теги a и b. Они не входят в очистку Compose. Проверить их принадлежность перед отдельным удалением. Без доступных образов ограничиться config и отдельно отметить отсутствие проверки запуска.

## Как проходит проверка

1. Проверяются имена проектов, точный состав сетей, DNS-имена, отсутствие фиксированных контейнеров, портов, внешних томов, сборки приложений и регистрации в nginx-proxy.
2. Создаются edge-monino, edge-4stage, edge-smeta и stage-smeta-integration с общим префиксом. Внутренние сети и тома получают префикс соответствующего Compose-проекта.
3. Compose создаёт контейнеры без запуска. На Docker Desktop первый start иногда оставляет состояние Created, поэтому сценарий запускает контейнеры отдельно по графу зависимостей, с ограниченными повторами и проверкой готовности. SQL, runner и конфиг Nginx копируются непосредственно во временные контейнеры.
4. Первым запускается Manager с Directus и PostgreSQL. После миграций 4stage и готовности CMS штатное [наполнение 4stage](../../../4stage/deploy/fixture.mjs) читает комплекты Manager из сетевого пространства CMS и создаёт тестовую главную страницу. Monino Tools получает [тестовые данные](../../../monino-tools-nginx/fixture.js) на чистых томах и применяет миграции API.
5. Проверяются фактические участники всех четырёх сетей, подключения постоянных сервисов и HTTP-запросы к /api/health Manager из web и cms. Успех завершают строки OK и Cleanup OK. Доступ из браузера, TLS, Basic Auth и публичные маршруты проверяются отдельно в [режиме routes](i3-routes.md).

При ошибке сохранить только префикс и обезличенные статусы. В finally сценарий завершает свои проекты и удаляет их временные тома и сети. После аварийного прерывания сверить имена и метки com.docker.compose.project, для внешних сетей — infra.rehearsal. Удалять только проверенные ресурсы этого запуска. Не перезапускать Docker ради очистки и не применять глобальный prune.
