"""Model provider adapter. Keep credentials in environment variables only."""

import json
import os
import urllib.error
import urllib.request


class ModelError(RuntimeError):
    pass


class OpenAICompatibleProvider:
    def __init__(self, api_key=None, base_url=None, model=None, timeout=90):
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY")
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-4.1-mini")
        self.timeout = timeout

    def complete(self, system: str, user: str, max_tokens=900) -> str:
        payload = self._request([{"role": "system", "content": system}, {"role": "user", "content": user}], max_tokens)
        try:
            return payload["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError("Model API response did not contain a message") from exc

    def complete_agent(self, system: str, user: str, tool_registry, agent: dict,
                       run_id: str, task_id: str, max_tokens=900, max_tool_calls=8) -> str:
        """Run one agent turn, mediating every model tool call through the registry."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        specifications = tool_registry.specifications_for(agent)
        if not specifications:
            return self.complete(system, user, max_tokens)
        call_count = 0
        while call_count < max_tool_calls:
            payload = self._request(messages, max_tokens, specifications)
            try:
                message = payload["choices"][0]["message"]
            except (KeyError, IndexError, TypeError) as exc:
                raise ModelError("Model API response did not contain a message") from exc
            calls = message.get("tool_calls") or []
            if not calls:
                return message.get("content") or ""
            messages.append(message)
            for call in calls:
                call_count += 1
                function = call.get("function", {})
                name = function.get("name", "unknown")
                raw_arguments = function.get("arguments", "{}")
                try:
                    arguments = json.loads(raw_arguments)
                except (TypeError, json.JSONDecodeError):
                    arguments = None
                try:
                    result = tool_registry.invoke(name, arguments, agent, run_id, task_id)
                    content = json.dumps(result, ensure_ascii=False)
                except Exception as exc:
                    content = json.dumps({"error": str(exc)}, ensure_ascii=False)
                messages.append({"role": "tool", "tool_call_id": call.get("id", "missing-id"), "content": content})
                if call_count >= max_tool_calls:
                    break
        return "Tool-call limit reached. Report completed tool results and remaining work to the CEO."

    def _request(self, messages, max_tokens, tools=None):
        if not self.api_key:
            raise ModelError("Set OPENAI_API_KEY to run agents. See README.md.")
        request_body = {"model": self.model, "max_tokens": max_tokens, "messages": messages}
        if tools:
            request_body["tools"] = tools
            request_body["tool_choice"] = "auto"
        body = json.dumps(request_body).encode()
        request = urllib.request.Request(f"{self.base_url}/chat/completions", data=body,
                                         headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            raise ModelError(f"Model API returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ModelError(f"Model API request failed: {type(exc).__name__}: {exc}") from exc
        return payload
