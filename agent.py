"""
agent.py — JARVIS v3 Agent Core
Goal → Plan → Execute → Verify → Re-plan loop.
Flat imports — no src.* paths needed.
"""
from __future__ import annotations
import json, logging, re
from dataclasses import dataclass, field
from typing import Any, Generator

logger = logging.getLogger(__name__)


@dataclass
class StepResult:
    tool: str
    args: dict
    description: str
    result: str
    success: bool
    iteration: int


@dataclass
class TaskSession:
    goal: str
    iteration: int = 0
    retries: int = 0
    tool_log: list[dict] = field(default_factory=list)

    def record(self, tool: str, args: dict, result: str) -> None:
        self.tool_log.append({"tool": tool, "args": args, "result": result[:300]})
        self.iteration += 1

    def context_summary(self) -> str:
        if not self.tool_log:
            return ""
        lines = [f"[{e['tool']}] {e['result'][:200]}" for e in self.tool_log[-4:]]
        return "Recent steps:\n" + "\n".join(lines)


class JarvisAgent:
    def __init__(self, router=None, memory=None, safety=None,
                 plugins=None, config=None) -> None:
        self.router  = router
        self.memory  = memory
        self.safety  = safety
        self.plugins = plugins
        self.config  = config
        self.max_tool_rounds = int((config.get("agent.max_tool_rounds") if config else None) or 8)
        self.max_replan      = int((config.get("agent.max_replan") if config else None) or 2)

    # ── Public ────────────────────────────────────────────────────────────────
    def run(self, user_input: str) -> dict[str, Any]:
        session = TaskSession(goal=user_input)
        all_details: list[StepResult] = []
        final = ""

        for attempt in range(self.max_replan + 1):
            plan  = self._plan(user_input, session, attempt)
            steps = plan.get("steps", [])

            if not steps:
                final = self._direct_answer(user_input)
                break

            step_results, any_ok = self._execute_steps(steps, session)
            all_details.extend(step_results)

            if any_ok:
                final = self._synthesize(user_input, all_details)
                break
            if attempt < self.max_replan:
                session.retries += 1
            else:
                final = "Could not complete the task.\n" + self._failure_summary(all_details)

        if self.memory and final:
            try:
                self.memory.store(user_input, final)
            except Exception:
                pass

        return {"status": "complete", "response": final or "Done.",
                "steps": session.iteration, "details": [vars(d) for d in all_details]}

    def stream_run(self, user_input: str) -> Generator[str, None, None]:
        session = TaskSession(goal=user_input)
        all_details: list[StepResult] = []

        for attempt in range(self.max_replan + 1):
            plan  = self._plan(user_input, session, attempt)
            steps = plan.get("steps", [])

            if not steps:
                yield from self._stream_direct(user_input)
                return

            for step in steps:
                session.iteration += 1
                tool = step.get("tool", "")
                args = step.get("args", {})
                desc = step.get("description", tool)
                yield f"\r🔧 {desc}…"
                result_str = self._dispatch(tool, args)
                ok = getattr(self._verify(tool, args, result_str), "success", True)
                session.record(tool, args, result_str)
                all_details.append(StepResult(tool=tool, args=args, description=desc,
                                              result=result_str, success=ok,
                                              iteration=session.iteration))

            if any(d.success for d in all_details):
                break
            if attempt < self.max_replan:
                session.retries += 1
            else:
                yield "\n⚠️ Could not complete all steps.\n"
                return

        yield "\r"
        yield from self._stream_synthesize(user_input, all_details)

    # ── Planning ──────────────────────────────────────────────────────────────
    def _plan(self, user_input: str, session: TaskSession, attempt: int = 0) -> dict:
        if self.router is None:
            return {"steps": []}
        mem_ctx = ""
        if self.memory:
            try:
                mem_ctx = self.memory.inject_context(user_input, "")[:500]
            except Exception:
                pass
        failure_note = ""
        if attempt > 0:
            failure_note = (f"\nAttempt {attempt} failed. Try DIFFERENT tools.\n"
                            + session.context_summary())

        prompt = f"""You are JARVIS. Output ONLY valid JSON to plan this task.

Available tools:
read_file(path), write_file(path,content), list_dir(path), search_files(query,root),
delete_file(path), system_info(metric), open_app(name), open_url(url),
search_web(query), get_clipboard(), set_clipboard(text),
take_screenshot(), describe_screenshot(), ocr_image(path),
summarize_pdf(path), extract_tables(path), search_in_document(path,query),
browser.list_tabs(), browser.switch_tab(index), browser.media_play(),
browser.media_pause(), browser.media_toggle(), browser.media_volume(delta),
browser.media_mute(), browser.media_fullscreen(), browser.media_skip(seconds),
browser.media_restart(), browser.media_status(), browser.goto(url),
browser.search(query), browser.extract_page_text(), browser.get_page_info(),
username_search(username), social_search(name), email_breach_check(email),
email_format_guess(domain), whois_lookup(domain), dns_lookup(domain,record_type),
subdomain_enum(domain), ssl_cert_info(domain), wayback_lookup(url),
tech_stack(domain), ip_osint(ip_or_host), port_scan(host,ports),
generate_dorks(target,dork_type), google_dork(query), github_user_osint(username),
github_secret_search(repo), extract_metadata(file_path),
reverse_image_search(image_path_or_url), phone_lookup(number),
full_domain_report(domain), full_person_report(name,extras)
{self._plugin_tools()}

JSON format:
{{"steps": [{{"tool": "tool_name", "args": {{"key": "value"}}, "description": "what this does"}}]}}

For pure conversation (no tool needed): {{"steps": []}}

Memory context: {mem_ctx}
{failure_note}
Task: {user_input}"""

        try:
            raw = self.router.chat_sync([{"role": "user", "content": prompt}])
            return self._parse_json(raw)
        except Exception as e:
            logger.warning("Planning failed: %s", e)
            return {"steps": []}

    def _plugin_tools(self) -> str:
        if not self.plugins:
            return ""
        try:
            tools = self.plugins.list_tools()[:6]
            return ", ".join(f"plugin.{t}()" for t in tools) if tools else ""
        except Exception:
            return ""

    # ── Execution ─────────────────────────────────────────────────────────────
    def _execute_steps(self, steps: list[dict], session: TaskSession):
        results, any_ok = [], False
        for step in steps:
            session.iteration += 1
            tool = step.get("tool", "")
            args = step.get("args", {})
            result_str = self._dispatch(tool, args)
            ok = getattr(self._verify(tool, args, result_str), "success", True)
            any_ok = any_ok or ok
            session.record(tool, args, result_str)
            results.append(StepResult(tool=tool, args=args,
                                      description=step.get("description", tool),
                                      result=result_str, success=ok,
                                      iteration=session.iteration))
        return results, any_ok

    def _dispatch(self, tool: str, args: dict) -> str:
        try:
            if self.safety and self.safety.requires_confirmation(tool):
                detail = f"Tool: {tool}\nArgs: {json.dumps(args, default=str)[:200]}"
                if not self.safety.request_confirmation(tool, detail):
                    return f"[Denied] User did not confirm: {tool}"

            if tool.startswith("browser."):
                return self._dispatch_browser(tool, args)
            if tool.startswith("plugin."):
                name = tool[7:]
                return str(self.plugins.execute_tool(name, **args)) if self.plugins else "No plugins"
            return self._dispatch_builtin(tool, args)
        except Exception as e:
            logger.exception("Dispatch error: %s", tool)
            return f"Error in {tool}: {e}"

    def _dispatch_builtin(self, tool: str, args: dict) -> str:
        import file_tools, system_tools, web_tools, pdf_tools, vision_tools, osint_tools
        table = {
            "read_file":             lambda: file_tools.read_file(**args),
            "write_file":            lambda: file_tools.write_file(**args),
            "list_dir":              lambda: file_tools.list_dir(**args),
            "search_files":          lambda: file_tools.search_files(**args),
            "delete_file":           lambda: file_tools.delete_file(**args),
            "system_info":           lambda: system_tools.system_info(**args),
            "open_app":              lambda: system_tools.open_app(**args),
            "open_url":              lambda: system_tools.open_url(**args),
            "take_screenshot":       lambda: system_tools.take_screenshot(),
            "describe_screenshot":   lambda: vision_tools.describe_screenshot(self.router),
            "ocr_image":             lambda: vision_tools.ocr_image(**args),
            "get_clipboard":         lambda: system_tools.get_clipboard(),
            "set_clipboard":         lambda: system_tools.set_clipboard(**args),
            "run_shell":             lambda: system_tools.run_shell(**args),
            "search_web":            lambda: web_tools.search_web(**args),
            "fetch_url":             lambda: web_tools.fetch_url(**args),
            "summarize_pdf":         lambda: pdf_tools.summarize_pdf(self.router, **args),
            "extract_tables":        lambda: pdf_tools.extract_tables(**args),
            "search_in_document":    lambda: pdf_tools.search_in_document(**args),
            # ── OSINT ──────────────────────────────────────────────────────
            "username_search":       lambda: osint_tools.username_search(**args),
            "social_search":         lambda: osint_tools.social_search(**args),
            "email_breach_check":    lambda: osint_tools.email_breach_check(**args),
            "email_format_guess":    lambda: osint_tools.email_format_guess(**args),
            "whois_lookup":          lambda: osint_tools.whois_lookup(**args),
            "dns_lookup":            lambda: osint_tools.dns_lookup(**args),
            "subdomain_enum":        lambda: osint_tools.subdomain_enum(**args),
            "ssl_cert_info":         lambda: osint_tools.ssl_cert_info(**args),
            "wayback_lookup":        lambda: osint_tools.wayback_lookup(**args),
            "tech_stack":            lambda: osint_tools.tech_stack(**args),
            "ip_osint":              lambda: osint_tools.ip_osint(**args),
            "port_scan":             lambda: osint_tools.port_scan(**args),
            "generate_dorks":        lambda: osint_tools.generate_dorks(**args),
            "google_dork":           lambda: osint_tools.google_dork(**args),
            "github_user_osint":     lambda: osint_tools.github_user_osint(**args),
            "github_secret_search":  lambda: osint_tools.github_secret_search(**args),
            "extract_metadata":      lambda: osint_tools.extract_metadata(**args),
            "reverse_image_search":  lambda: osint_tools.reverse_image_search(**args),
            "phone_lookup":          lambda: osint_tools.phone_lookup(**args),
            "full_domain_report":    lambda: osint_tools.full_domain_report(**args),
            "full_person_report":    lambda: osint_tools.full_person_report(**args),
        }
        fn = table.get(tool)
        if fn:
            r = fn()
            return str(r) if r is not None else "Done."
        return f"Unknown tool: {tool}"

    def _dispatch_browser(self, tool: str, args: dict) -> str:
        try:
            from browser_tools import get_browser
            return get_browser(self.config).execute(tool.split(".", 1)[1], args)
        except Exception as e:
            return f"Browser error: {e}"

    def _verify(self, tool: str, args: dict, result: str):
        if self.safety:
            try:
                return self.safety.verify_tool_result(tool, args, result)
            except Exception:
                pass
        return None

    # ── Synthesis ─────────────────────────────────────────────────────────────
    def _synthesize(self, user_input: str, details: list[StepResult]) -> str:
        if not self.router or not details:
            return "Task complete."
        ctx = "\n".join(f"[{d.tool}] {d.result[:600]}" for d in details if d.success)
        prompt = (f"You are JARVIS. User asked: {user_input}\n\n"
                  f"Tool results:\n{ctx}\n\n"
                  "Give a concise natural-language answer. Don't show JSON or tool names.")
        return self.router.chat_sync([{"role": "user", "content": prompt}])

    def _stream_synthesize(self, user_input: str, details: list[StepResult]):
        if not self.router or not details:
            yield "Task complete."; return
        ctx = "\n".join(f"[{d.tool}] {d.result[:600]}" for d in details if d.success)
        prompt = (f"You are JARVIS. User asked: {user_input}\n\nTool results:\n{ctx}\n\n"
                  "Give a concise natural-language answer.")
        yield from self.router.chat([{"role": "user", "content": prompt}])

    def _direct_answer(self, user_input: str) -> str:
        if not self.router:
            return "LLM not connected."
        sys = "You are JARVIS, a helpful local AI assistant."
        if self.memory:
            try:
                sys = self.memory.inject_context(user_input, sys) or sys
            except Exception:
                pass
        return self.router.chat_sync([{"role": "system", "content": sys},
                                       {"role": "user", "content": user_input}])

    def _stream_direct(self, user_input: str):
        if not self.router:
            yield "LLM not connected."; return
        sys = "You are JARVIS, a helpful local AI assistant."
        if self.memory:
            try:
                sys = self.memory.inject_context(user_input, sys) or sys
            except Exception:
                pass
        yield from self.router.chat([{"role": "system", "content": sys},
                                      {"role": "user", "content": user_input}])

    def _failure_summary(self, details: list[StepResult]) -> str:
        failed = [d for d in details if not d.success]
        if not failed:
            return ""
        return "Errors:\n" + "\n".join(f"  • {d.tool}: {d.result[:120]}" for d in failed[:4])

    @staticmethod
    def _parse_json(text: str) -> dict:
        text = text.strip()
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
        m = re.search(r"\{[\s\S]*\}", text, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
        return {"steps": []}
