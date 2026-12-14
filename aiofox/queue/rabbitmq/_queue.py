from __future__ import annotations

from typing import Any, Callable

import pika

from aiofox.queue import BaseQueue


class PriorityQueue(BaseQueue):
    def qsize(self) -> int:
        declared = self.server.queue_declare(queue=self.key, passive=True)
        return int(declared.method.message_count)

    def push(self, request: dict) -> None:
        data = self._encode_request(request)
        score = request.get('priority', 1)

        self.server.basic_publish(
            properties=pika.BasicProperties(priority=score),
            exchange='',
            routing_key=self.key,
            body=data
        )

    def on_message(self, ch: Any, method: Any, properties: Any, body: bytes) -> None:
        pass

    def m_pop(self, on_message_callback: Callable[..., Any] | None = None, auto_ack: bool = False) -> None:
        if not on_message_callback:
            on_message_callback = self.on_message
        self.server.basic_consume(
            on_message_callback=on_message_callback,
            queue=self.key,
            auto_ack=auto_ack
        )
        self.server.start_consuming()

    def pop(self, auto_ack: bool = False) -> tuple[Any, Any] | None:
        _method, _, _body = self.server.basic_get(queue=self.key, auto_ack=auto_ack)
        if all([isinstance(_body, bytes), _body is not None]):
            return _method, self._decode_request(_body)
        return None, None

    def finish(self, method: Any) -> None:
        self.server.basic_ack(delivery_tag=method.delivery_tag)


class RabbitMq:
    __mq_instance: Any = None
    __mq_connection_instance: Any = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = self.validator(kwargs)

    @staticmethod
    def validator(params: dict) -> dict:
        params.setdefault('host', '127.0.0.1')
        params.setdefault('port', 5672)
        params.setdefault('username', None)
        params.setdefault('password', None)
        params.setdefault('max_priority', 100)
        params.setdefault('key', 'rabbitmq:queue')
        return params

    @property
    def get_channel(self) -> Any:
        if not self.__mq_instance:
            conn_kwargs: dict[str, Any] = {
                'host': self.kwargs['host'],
                'port': self.kwargs['port'],
            }
            if self.kwargs.get('username') and self.kwargs.get('password'):
                conn_kwargs['credentials'] = pika.PlainCredentials(
                    username=self.kwargs['username'],
                    password=self.kwargs['password'],
                )
            connection = pika.BlockingConnection(pika.ConnectionParameters(**conn_kwargs))
            channel = connection.channel()
            channel.queue_declare(
                queue=self.kwargs['key'],
                arguments={"x-max-priority": self.kwargs['max_priority']}
            )
            self.__mq_instance, self.__mq_connection_instance = channel, connection
        return self.__mq_instance

    def close(self) -> None:
        if self.__mq_instance:
            self.__mq_instance.close()
            self.__mq_connection_instance.close()


def priority_queue(key: str, mq: dict) -> PriorityQueue:
    """
    # unit test example
    def run():
        queue = rabbitmq_client('message:queue')
        for i in range(5):
            queue.push({"url": f"https://www.baidu.com/?kw={i}", "task_id": '123'})
        while 1:
            method, msg = queue.pop()
            print(msg)
            if not msg:
                break
            time.sleep(1)
            if method:
                queue.finish(method)

    run()

    """
    params = dict(mq)
    params.setdefault('key', key)
    server = RabbitMq(**params).get_channel
    return PriorityQueue(server=server, key=key)


spider_priority_queue = priority_queue
