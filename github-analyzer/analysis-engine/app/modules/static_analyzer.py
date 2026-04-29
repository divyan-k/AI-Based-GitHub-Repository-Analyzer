"""Static analyzer orchestration and normalization."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.schemas.finding import RawFinding, Severity
from app.schemas.manifest import RepoManifest


class StaticAnalyzer:
    def __init__(self) -> None:
        self.semaphore = asyncio.Semaphore(4)
        self.timeout_seconds = 120
        self.pylint_score: float | None = None
        self.partial_tools: set[str] = set()

    async def analyze(self, manifest: RepoManifest, repo_path: str) -> list[RawFinding]:
        self.partial_tools = set()
        self.pylint_score = None
        tools = self._select_tools(manifest)
        tasks = [self._run_tool(tool=tool, repo_path=repo_path) for tool in tools]
        tool_outputs = await asyncio.gather(*tasks)

        all_findings: list[RawFinding] = []
        for tool_name, payload in tool_outputs:
            all_findings.extend(self._normalize(tool_name, payload))
        return all_findings

    def _select_tools(self, manifest: RepoManifest) -> list[str]:
        langs = {lang.lower() for lang in manifest.languages}
        selected = {"semgrep"}
        if "python" in langs:
            selected.update({"pylint", "radon", "bandit"})
        if "javascript" in langs or "typescript" in langs:
            selected.add("eslint")
        return sorted(selected)

    async def _run_tool(self, tool: str, repo_path: str) -> tuple[str, list[dict]]:
        async with self.semaphore:
            cmd = self._tool_command(tool, repo_path)
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=repo_path,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_seconds)
            except asyncio.TimeoutError:
                self.partial_tools.add(tool)
                return tool, []
            except (FileNotFoundError, PermissionError, OSError):
                self.partial_tools.add(tool)
                return tool, []

            decoded = stdout.decode("utf-8", errors="ignore").strip()
            if not decoded:
                return tool, []
            return tool, self._safe_json_load(decoded)

    def _tool_command(self, tool: str, repo_path: str) -> list[str]:
        if tool == "pylint":
            return ["pylint", repo_path, "--output-format=json", "--score=y"]
        if tool == "radon":
            return ["radon", "cc", repo_path, "-j"]
        if tool == "bandit":
            return ["bandit", "-r", repo_path, "-f", "json"]
        if tool == "eslint":
            return ["eslint", repo_path, "--format", "json"]
        return ["semgrep", "--json", "--quiet", "--config", "auto", repo_path]

    def _safe_json_load(self, payload: str) -> list[dict]:
        try:
            value = json.loads(payload)
        except json.JSONDecodeError:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
        return []

    def _normalize(self, tool: str, payload: list[dict]) -> list[RawFinding]:
        if tool == "pylint":
            return self._normalize_pylint(payload)
        if tool == "radon":
            return self._normalize_radon(payload)
        if tool == "bandit":
            return self._normalize_bandit(payload)
        if tool == "eslint":
            return self._normalize_eslint(payload)
        return self._normalize_semgrep(payload)

    def _normalize_pylint(self, payload: list[dict]) -> list[RawFinding]:
        findings: list[RawFinding] = []
        for item in payload:
            if "score" in item:
                try:
                    self.pylint_score = float(item["score"])
                except (TypeError, ValueError):
                    self.pylint_score = None
                continue
            findings.append(
                RawFinding(
                    tool="pylint",
                    file=item.get("path", ""),
                    line=max(int(item.get("line", 1)), 1),
                    rule_id=str(item.get("symbol", "pylint")),
                    message=str(item.get("message", "")),
                    severity=self._map_text_severity(item.get("type", "info")),
                )
            )
        return findings

    def _normalize_radon(self, payload: list[dict]) -> list[RawFinding]:
        findings: list[RawFinding] = []
        for file_map in payload:
            for file_path, blocks in file_map.items():
                if not isinstance(blocks, list):
                    continue
                for block in blocks:
                    complexity = int(block.get("complexity", 0))
                    if complexity < 10:
                        continue
                    severity = Severity.CRITICAL if complexity >= 20 else Severity.HIGH
                    findings.append(
                        RawFinding(
                            tool="radon",
                            file=file_path,
                            line=max(int(block.get("lineno", 1)), 1),
                            rule_id=f"CC{complexity}",
                            message=f"High cyclomatic complexity: {complexity}",
                            severity=severity,
                        )
                    )
        return findings

    def _normalize_bandit(self, payload: list[dict]) -> list[RawFinding]:
        findings: list[RawFinding] = []
        for item in payload:
            for result in item.get("results", []):
                findings.append(
                    RawFinding(
                        tool="bandit",
                        file=str(result.get("filename", "")),
                        line=max(int(result.get("line_number", 1)), 1),
                        rule_id=str(result.get("test_id", "bandit")),
                        message=str(result.get("issue_text", "")),
                        severity=self._map_text_severity(result.get("issue_severity", "LOW")),
                    )
                )
        return findings

    def _normalize_eslint(self, payload: list[dict]) -> list[RawFinding]:
        findings: list[RawFinding] = []
        for item in payload:
            file_path = str(item.get("filePath", ""))
            for message in item.get("messages", []):
                findings.append(
                    RawFinding(
                        tool="eslint",
                        file=file_path,
                        line=max(int(message.get("line", 1)), 1),
                        rule_id=str(message.get("ruleId") or "eslint"),
                        message=str(message.get("message", "")),
                        severity=self._map_eslint_severity(int(message.get("severity", 1))),
                    )
                )
        return findings

    def _normalize_semgrep(self, payload: list[dict]) -> list[RawFinding]:
        findings: list[RawFinding] = []
        for item in payload:
            for result in item.get("results", []):
                extra = result.get("extra", {})
                start = result.get("start", {})
                findings.append(
                    RawFinding(
                        tool="semgrep",
                        file=str(result.get("path", "")),
                        line=max(int(start.get("line", 1)), 1),
                        rule_id=str(result.get("check_id", "semgrep")),
                        message=str(extra.get("message", "")),
                        severity=self._map_text_severity(extra.get("severity", "INFO")),
                    )
                )
        return findings

    def _map_eslint_severity(self, value: int) -> Severity:
        if value >= 2:
            return Severity.HIGH
        if value == 1:
            return Severity.MEDIUM
        return Severity.INFO

    def _map_text_severity(self, value: str) -> Severity:
        val = str(value).strip().upper()
        if val in {"CRITICAL", "E", "ERROR", "FATAL"}:
            return Severity.CRITICAL
        if val in {"HIGH", "WARNING", "WARN"}:
            return Severity.HIGH
        if val in {"MEDIUM", "CONVENTION", "REFACTOR"}:
            return Severity.MEDIUM
        if val in {"LOW", "INFO"}:
            return Severity.LOW
        return Severity.INFO
