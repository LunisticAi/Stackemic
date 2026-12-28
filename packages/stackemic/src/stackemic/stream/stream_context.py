from typing import Any, AsyncGenerator, Generator, Union, cast


class StreamingContext:
    def __init__(
        self,
        generator: Union[Generator, AsyncGenerator],
        session: Any,
        session_proxy: Any = None,
    ):
        self.generator = generator
        self.session = session
        self.session_proxy = session_proxy

    async def __aiter__(self) -> AsyncGenerator[Any, None]:
        is_async = hasattr(self.generator, "__aiter__")

        try:
            self._bind_session()

            if is_async:
                async_generator = cast(AsyncGenerator[Any, None], self.generator)
                async for chunk in async_generator:
                    self._bind_session()
                    yield chunk
            else:
                sync_generator = cast(Generator[Any, None, None], self.generator)
                for chunk in sync_generator:
                    self._bind_session()
                    yield chunk

        finally:
            self._cleanup()

    def _bind_session(self) -> None:
        if self.session_proxy and self.session:
            try:
                self.session_proxy.bind(self.session)
            except Exception:
                pass

    def _cleanup(self) -> None:
        if self.session_proxy:
            try:
                self.session_proxy.clear()
            except Exception:
                pass
