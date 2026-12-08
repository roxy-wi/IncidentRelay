---
title: Yandex Monium
description: Приём срабатываний и восстановлений из Monium через Yandex Cloud Functions.
---

# Yandex Monium

Когда состояние алерта меняется, Monium вызывает Python-функцию. Функция отправляет уведомление на маршрут IncidentRelay с источником Yandex Monium. Для её работы достаточно стандартной библиотеки Python.

## Подключение проекта

1. В IncidentRelay создайте маршрут для проекта Monium. Выберите источник **Yandex Monium**, назначьте команду и скопируйте токен приёма маршрута. Используйте отдельный маршрут для каждого проекта, чтобы алерты с одинаковыми идентификаторами из разных проектов обрабатывались независимо.
2. В Yandex Cloud Functions создайте функцию с окружением Python 3. Скопируйте файл `examples/yandex_monium/index.py` из релиза IncidentRelay в функцию под именем `index.py`. Укажите точку входа `index.handler` и таймаут выполнения 30 секунд. [Исходный код функции](https://github.com/roxy-wi/IncidentRelay/blob/v2.7.0/examples/yandex_monium/index.py)
3. В переменной `INCIDENTRELAY_WEBHOOK_URL` укажите полный HTTPS-адрес вебхука, доступный из функции, например `https://relay.example.com/api/integrations/yandex-monium`. Сохраните токен маршрута в Lockbox и передайте его значение в версию функции как переменную `INCIDENTRELAY_ROUTE_TOKEN`. Назначьте сервисному аккаунту функции роль `lockbox.payloadViewer` на этот секрет. [Передача секрета Lockbox в функцию](https://yandex.cloud/ru/docs/functions/operations/function/lockbox-secret-transmit)
4. Включите асинхронный вызов для версии функции, задайте число повторных попыток и выберите сервисный аккаунт с правом вызова. При ошибке HTTP или таймауте соединения вызов завершится ошибкой, и Cloud Functions сможет повторить его. [Настройка асинхронного вызова](https://yandex.cloud/ru/docs/functions/operations/function/function-invoke-async)
5. В Monium откройте **Алерты и SLO → Способы уведомления** и создайте канал с методом **Cloud Function**. Выберите функцию и сервисный аккаунт с ролями `functions.functionInvoker` и `functions.viewer`. Подключите канал к алерту и включите **OK** в список отправляемых статусов. [Настройка канала в Monium](https://yandex.cloud/ru/docs/monium/operations/alert/create-channel-function)

Оставьте поле группировки маршрута пустым (`[]`), чтобы каждый подалерт имел свою группу. Функция формирует ключ дедупликации автоматически. Ранее настроенные маршруты Webhook продолжают принимать события на `/api/integrations/webhook`. При переходе дождитесь восстановления открытых алертов старого маршрута, затем переключите URL и токен.

## Обработка состояний

| Полученный статус Monium | Статус в IncidentRelay | Важность |
|---|---|---|
| Alarm | Firing | Critical |
| Warning | Firing | Warning |
| No data | Firing | Warning |
| Error | Firing | Critical |
| OK | Resolved | Info |

Внутри маршрута функция определяет алерт по `alertId` и полному набору меток подалерта. Повторное срабатывание обновляет открытый алерт. Восстановление одного хоста закрывает только его алерт. Метки Monium доступны в правилах выбора сервиса. В текст сообщения попадает аннотация `description` или `summary`. IncidentRelay обрабатывает события в порядке получения. Если запоздавший Alarm придёт после OK, он может открыть новый алерт.

## Проверка доставки

На вкладке **Тестирование** дважды вызовите функцию с этим событием.

```json
{
  "alertId": "monium-integration-test",
  "alertName": "Задержка базы данных",
  "alertStatus": "ALARM",
  "labels": {"host": "db1"},
  "annotations": {"description": "Время ответа превысило порог"}
}
```

Проверьте, что в IncidentRelay на маршруте открыт один алерт для `db1`. Измените только `alertStatus` на `OK` и повторите вызов. Тот же алерт должен перейти в состояние Resolved. Чтобы проверить привязку канала, вызовите срабатывание и восстановление тестового алерта в самом Monium.
