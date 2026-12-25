"""
GitHub Copilot provider adapter.

Wraps the official github-copilot-sdk (Python) in a synchronous interface
that matches the translator.py provider contract.

Architecture
------------
The SDK is fully async.  This adapter runs a dedicated event loop on a
background daemon thread so sync callers never block the main thread
waiting for asyncio machinery.  One CopilotClient (= one CLI sub-process)
is kept alive for the entire translator lifetime; each translate call
creates a fresh session so conversation history never leaks between
translations.

Authentication (SDK priority order)
------------------------------------
1. COPILOT_GITHUB_TOKEN  – recommended for explicit Copilot usage
2. GH_TOKEN              – GitHub CLI compatible
3. GITHUB_TOKEN          – GitHub Actions / general compatible
4. Stored copilot CLI credentials  (from `copilot login`)
5. GitHub CLI credentials (from `gh auth login`)

Quick setup
-----------
  pip install github-copilot-sdk
  python -m copilot download-runtime   # one-time: fetches the CLI binary
  # Then EITHER:
  gh auth login                        # reuse existing GitHub CLI token
  # OR add to .env:
  COPILOT_GITHUB_TOKEN=<your_token>    # explicit token (from `gh auth token`)
"""

import asyncio
import contextlib
import logging
import os
import threading
from typing import Optional

logger = logging.getLogger(__name__)


class GithubCopilotProvider:
    """
    Synchronous wrapper around the async github-copilot-sdk.

    Usage::

        provider = GithubCopilotProvider(config_dict)
        if provider.initialize():
            response = provider.call("Translate this text")
        provider.shutdown()   # optional; background thread is a daemon
    """

    def __init__(self, config: dict):
        self.model: str = config.get('model', 'claude-sonnet-5')

        # Token resolution: prefer explicit Copilot token, fall back to GH_TOKEN
        self._token: Optional[str] = (
            os.getenv('COPILOT_GITHUB_TOKEN')
            or os.getenv('GH_TOKEN')
            or os.getenv('GITHUB_TOKEN')
        )

        self._client = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready: bool = False

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def initialize(self) -> bool:
        """
        Start the background event loop and the Copilot CLI process.
        Returns True on success.
        """
        try:
            from copilot import CopilotClient  # noqa: F401 — verify SDK installed
        except ImportError:
            logger.warning(
                "github-copilot-sdk 未安装。请运行:\n"
                "  pip install github-copilot-sdk\n"
                "  python -m copilot download-runtime"
            )
            return False

        try:
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._run_event_loop,
                daemon=True,
                name="copilot-event-loop",
            )
            self._thread.start()

            future = asyncio.run_coroutine_threadsafe(
                self._async_start(), self._loop
            )
            future.result(timeout=60)   # wait up to 60 s for CLI to start
            self._ready = True
            logger.info(
                f"✓ GitHub Copilot 客户端初始化成功 (model: {self.model})"
            )
            return True
        except Exception as exc:
            logger.warning(f"GitHub Copilot 客户端初始化失败: {exc}")
            self._cleanup_loop()
            return False

    def shutdown(self):
        """Stop the background event loop.

        Called via atexit.  We intentionally skip client.stop() here: sending
        a JSON-RPC shutdown message during interpreter teardown races with
        Python's global ThreadPoolExecutor shutdown (_global_shutdown flag in
        concurrent.futures.thread) and produces a noisy RuntimeError + WARNING
        from inside the SDK before we can intercept it.

        The background thread is daemonised, so Python will kill it (and the
        CLI subprocess) automatically when the process exits.
        """
        if not self._ready:
            return
        self._ready = False
        self._cleanup_loop()
        logger.debug("GitHub Copilot 客户端已关闭")

    # ── Public API (sync) ────────────────────────────────────────────────────

    def call(self, prompt: str, timeout: int = 120, model: Optional[str] = None,
             reasoning_effort: Optional[str] = None) -> Optional[str]:
        """
        Send *prompt* to the Copilot model and return the full response text.
        Creates a fresh, isolated session per call (no shared conversation
        history between translation batches).

        Returns None on error or timeout.
        """
        if not self._ready or not self._loop:
            return None
        future = asyncio.run_coroutine_threadsafe(
            self._async_call(prompt, timeout, model or self.model, reasoning_effort), self._loop
        )
        try:
            # Extra margin covers session create/abort/delete around the model wait
            return future.result(timeout=timeout + 30)
        except Exception as exc:
            future.cancel()
            logger.error(f"GitHub Copilot 调用失败: {str(exc) or type(exc).__name__}")
            return None

    # ── Internal async helpers ─────────────────────────────────────────────────

    def _run_event_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    async def _async_start(self):
        from copilot import CopilotClient

        kwargs: dict = {}
        if self._token:
            kwargs['github_token'] = self._token

        self._client = CopilotClient(**kwargs)
        await self._client.start()

    async def _async_call(self, prompt: str, timeout: float, model: str,
                          reasoning_effort: Optional[str]) -> Optional[str]:
        from copilot.session_events import AssistantMessageData, SessionIdleData
        from copilot.session import PermissionHandler

        result: Optional[str] = None
        done = asyncio.Event()

        # A fresh session per call → no residual translation context
        session = await self._client.create_session(
            on_permission_request=PermissionHandler.approve_all,
            model=model,
            reasoning_effort=reasoning_effort,
            # Replace the default Copilot CLI system prompt with a minimal one.
            # "replace" mode removes agent scaffolding — fine for translation tasks.
            system_message={
                "mode": "replace",
                "content": "You are a helpful assistant. Answer concisely.",
            },
        )
        session_id = session.session_id
        try:
            def on_event(event):
                nonlocal result
                match event.data:
                    case AssistantMessageData() as data:
                        result = data.content
                    case SessionIdleData():
                        done.set()

            session.on(on_event)
            await session.send(prompt)
            try:
                await asyncio.wait_for(done.wait(), timeout)
            except TimeoutError:
                # Otherwise the model keeps generating server-side for nobody
                with contextlib.suppress(Exception):
                    await session.abort()
                raise TimeoutError(f"超时（>{timeout}s），已中止该请求") from None
        finally:
            await self._client.delete_session(session_id)

        return result

    def _cleanup_loop(self):
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._loop = None
