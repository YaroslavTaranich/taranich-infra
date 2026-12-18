# Дополнения к продуктам

Здесь с I3 будут храниться Compose overrides и проверки маршрутов. Базовый Compose берём из релиза продукта вместе с его образами.

| Проект Compose | Продукт | Что проверить при подключении |
|---|---|---|
| monino-tools-nginx | Monino Tools | Сохранить имена томов и маршруты сайта, API и админки. Отдельно решить доступ к pgAdmin |
| first-stage | 4stage | Сайт через proxy и CMS через cms, доступ web и cms к Manager |
| make-smeta | Make Smeta | Basic Auth на Manager, запрет внешнего доступа к интеграции и Directus |

[Состав сервисов и версии](../environments/production/inventory.md) · [Сети после переключения](../ARCHITECTURE.md)
