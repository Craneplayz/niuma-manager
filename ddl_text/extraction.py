"""Skill-guided semantic drafts -> evidence-grounded v0.1 candidates.

The client boundary has no default provider, network, tools, or credentials.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .adapters import AgentError
from .classification import CandidateTasks, classify, filter_audit
from .contracts import ContractError, nonempty, normalize_record, require, validate_tasks
from .dates import combine_times
from .daily_tasks import expand_daily, requires_daily_template
from .time_validation import validate_time
from .draft_recovery import recover
from . import diagnostics
from contracts.recognition_errors import validation_detail
from contracts import mail_import
from . import mail_rules


SKILL_DIR = Path(__file__).resolve().parent / "skills/text-task-extraction"
MAX_DRAFT_BYTES = 1024 * 1024


class DraftClient(Protocol):
    def generate(self, instructions: str, record_json: str, settings, attempt: int) -> str:
        """Return JSON text. Trusted spawn-compatible client; provider added in #9.

        Keep instructions separate from record data in the provider protocol.
        Disable tools and unsolicited external calls; never log private inputs.
        """
        ...


def load_instructions():
    # Single maintained rule source shared with the portable Codex skill.
    return "\n\n".join((SKILL_DIR / name).read_text(encoding="utf-8") for name in
                       ("SKILL.md", "references/draft-schema.md", "references/examples.md"))


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reference(ref, available, extra=()):
    require(isinstance(ref, dict) and set(ref) == {"input_id", "quote"} | set(extra))
    require(isinstance(ref["input_id"], str) and ref["input_id"] in available)
    if not (nonempty(ref["quote"]) and ref["quote"] in available[ref["input_id"]]["text"]):
        raise AgentError('invalid_agent_output', True, 'draft_evidence')
    return {"input_id": ref["input_id"], "field": "text", "quote": ref["quote"]}


def compile_drafts(response, record, *, spans=None):
    """Validate semantic proposals and evidence; copy source metadata ourselves."""
    try:
        require(isinstance(response, str) and len(response.encode("utf-8")) <= MAX_DRAFT_BYTES)
        envelope = json.loads(response, object_pairs_hook=_object,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
    except (ValueError, RecursionError) as error:
        diagnostics.failure(error, stage="draft_validation", reason="draft_json",
                            line=getattr(error, "lineno", None), column=getattr(error, "colno", None))
        raise AgentError("invalid_agent_output", True, "draft_json") from None
    try:
        from jsonschema import Draft202012Validator
    except ImportError as error:
        diagnostics.failure(error, stage="prepare", reason="recognition_dependency")
        raise AgentError("agent_unavailable", False, "recognition_dependency") from None
    from .draft_schema import draft_schema
    schema_record = dict(record, evidence_catalog=spans) if spans is not None else record
    validator = Draft202012Validator(draft_schema(schema_record, historical=spans is None))
    if mail_import.is_import(record):
        fields = validator.schema["properties"]["tasks"]["items"]["properties"]
        excluded_items = []
        time_validator = validator.evolve(schema=fields["times"]["items"])
        envelope = mail_rules.normalize_envelope(envelope, record, spans, time_validator, excluded_items)
        drafts = envelope.get("tasks") if isinstance(envelope, dict) else None
        if isinstance(drafts, list) and 1 < len(drafts) <= 100:
            tasks = _compile_mail_items(envelope, record, spans, validator, excluded_items)
        else:
            tasks = _compile_envelope(envelope, record, spans, validator, excluded_items=excluded_items)
        if not tasks:
            kind = mail_rules.dominant_closed_type(excluded_items, record)
            if kind:
                tasks.warnings.extend(("category_ignored", mail_import.IGNORED_TYPE_PREFIX + kind))
        return tasks
    return _compile_envelope(envelope, record, spans, validator)


def _compile_mail_items(envelope, record, spans, validator, excluded_items):
    tasks, first_error = CandidateTasks(), None
    for index, draft in enumerate(envelope["tasks"], 1):
        try:
            batch = _compile_envelope(dict(envelope, tasks=[draft]), record, spans, validator,
                                      first_index=index, excluded_items=excluded_items)
        except AgentError as error:
            if error.code != "invalid_agent_output":
                raise
            first_error = first_error or error
            continue
        tasks.extend(batch)
        tasks.warnings.extend(w for w in batch.warnings if w not in tasks.warnings)
    if first_error:
        if not tasks:
            raise first_error  # No verified candidate. Preserve the normal correction and failure path.
        tasks.warnings.append("部分候选未通过事项或证据校验，已保留通过校验的事项。")
    return validate_tasks(tasks, record)


def _compile_envelope(envelope, record, spans, validator, *, first_index=1, excluded_items=None):
    from jsonschema import ValidationError
    stage = 'draft_schema'
    mail = mail_import.is_import(record)
    try:
        try:
            validator.validate(envelope)
        except ValidationError as error:
            failure = AgentError('invalid_agent_output', True, stage)
            failure.detail = validation_detail(error)
            raise failure from None
        if spans is not None:
            from .evidence_spans import expand
            envelope = expand(envelope, spans)
        stage = 'draft_semantics'
        if mail:
            envelope.pop("excluded_types", None)
        require(isinstance(envelope, dict) and set(envelope) == {"tasks"})
        drafts = envelope["tasks"]
        require(isinstance(drafts, list) and len(drafts) <= 100)
        available = {item["input_id"]: item for item in [record] + record["context"]}
        v02 = record.get("contract_version") == "0.2"
        tasks = CandidateTasks()
        windows = (record.get("quick_reference") or {}).get("daily_windows", {})
        repeated = set()
        if not drafts and v02 and not excluded_items:
            tasks.warnings.append("no_action: 未识别到需要执行的行动或变更。")
        for index, draft in enumerate(drafts, first_index):
            if mail:
                require(nonempty(draft["title"]) and any(ref["input_id"] == record["input_id"] for ref in draft["evidence"]))
                kind = mail_rules.classify(draft, record, excluded_items)
                if kind is None:
                    continue
                no_time_reason = draft.pop("no_time_reason")
                events = {}
            require(isinstance(draft, dict) and set(draft) - {"relevance", "repeat_window"} == {"title", "description", "prerequisites",
                    "notice_type", "target", "course", "evidence", "times", "review_reasons"})
            require(nonempty(draft["title"]) and isinstance(draft["description"], str))
            require(draft["notice_type"] in {"create", "update", "postpone", "cancel", "uncertain"})
            for key in ("prerequisites", "review_reasons"):
                require(isinstance(draft[key], list) and all(nonempty(s) for s in draft[key]))
            require(isinstance(draft["evidence"], list) and 0 < len(draft["evidence"]) <= 100)
            evidence = [_reference(ref, available) for ref in draft["evidence"]]
            if "relevance" in draft:
                relevance = draft["relevance"]
                require(isinstance(relevance, dict) and set(relevance) == {"state", "reason", "evidence"})
                require(relevance["state"] in {"current", "ongoing", "historical", "uncertain"})
                require(nonempty(relevance["reason"]))
                require(isinstance(relevance["evidence"], list) and len(relevance["evidence"]) <= 20)
                require(relevance["state"] == "current" or bool(relevance["evidence"]))
                evidence.extend(_reference(ref, available) for ref in relevance["evidence"])
            if v02:
                for ref in evidence:
                    ref["supports"] = ["title", "description"]
                    if draft["notice_type"] != "create":
                        ref["supports"].append("notice_type")
                    if any(step in ref["quote"] for step in draft["prerequisites"]):
                        ref["supports"].append("prerequisites")
            require(any(ref["input_id"] == record["input_id"] for ref in evidence))
            quoted_steps = [step for step in draft["prerequisites"] if any(step in ref["quote"] for ref in evidence)]
            if mail:
                draft["prerequisites"] = quoted_steps
            else:
                require(len(quoted_steps) == len(draft["prerequisites"]))
            reasons = list(draft["review_reasons"])
            target = draft["target"]
            require(draft["notice_type"] != "create" or target is None)
            if target is not None:
                target_evidence = _reference(target, available)
                if v02:
                    target_evidence["supports"] = ["target_reference"]
                evidence.append(target_evidence)
            elif draft["notice_type"] != "create":
                reasons.append("变更对象未能唯一确定，请查看原通知及上下文。")
            if draft["notice_type"] == "uncertain":
                reasons.append("通知性质尚不明确。")
            course, course_basis = record["course_or_project"], "provided"
            if course is None:
                course_basis = "unknown"
            if draft["course"] is not None:
                course_ref = draft["course"]
                course_evidence = _reference(course_ref, available, ("value",))
                if v02:
                    course_evidence["supports"] = ["course_or_project"]
                evidence.append(course_evidence)
                require(nonempty(course_ref["value"]) and course_ref["value"] in course_ref["quote"])
                if course is None:
                    course, course_basis = course_ref["value"], "inferred"
                    reasons.append("课程归属来自正文或上下文推断，请核实。")
                elif course_ref["value"] != course:
                    reasons.append("正文课程与上游课程标注不一致，保留上游标注待核实。")
            require(isinstance(draft["times"], list) and len(draft["times"]) <= 20)
            times, ends = [], []
            for ref in draft["times"]:
                time_evidence = _reference(ref, available, ("kind", "normalized"))
                if v02:
                    time_evidence["supports"] = ["deadline"]
                evidence.append(time_evidence)
                # Keep the v0.2 reference time shape, with its specific role for the calendar.
                normalized_ref = dict(ref, kind="reference") if ref["kind"] in ("event_start", "event_end") else ref
                source = available[ref["input_id"]]
                if mail:
                    normalized_ref = mail_rules.time_reference(normalized_ref, source)
                value = validate_time(normalized_ref, source)
                if mail and ref["kind"] in ("event_start", "event_end"):
                    if value["value"] is not None:
                        events[ref["kind"]] = value["value"]
                    continue
                (ends if ref["kind"] == "event_end" else times).append(value)
            deadline = combine_times(times, record.get("timezone"))
            if v02:
                if record.get("quick_reference") and deadline["kind"] == "reference" and deadline["status"] == "inferred":
                    deadline["role"] = ("event_start" if all(t["kind"] in ("event_start", "event_end") for t in draft["times"])
                                        else "background")
                if ends:
                    require(deadline.get("role") == "event_start" and len(ends) == 1 and
                            ends[0]["precision"] == deadline["precision"] and ends[0]["value"])
                    deadline["range_end"] = ends[0]["value"]
                if not times and record["text_quality"] == "complete":
                    deadline.update(status="not_provided", basis="完整正文未提供该行动的时间要求。")
                if deadline["kind"] == "reference" and deadline["status"] != "inferred":
                    deadline["kind"] = "unknown"
                    deadline["basis"] += " 引用的是参考活动时间，不能作为明确截止日期。"
                # Do not manufacture a quotation by concatenating separate messages.
                # All time quotes remain individually available in evidence.
                if times and not any(deadline["raw"] in item["text"] for item in available.values()):
                    deadline["raw"] = times[0]["raw"]
                    deadline["basis"] += " 多条时间原话见 evidence 中的 deadline 证据。"
            if deadline["status"] not in {"explicit", "not_provided"}:
                reasons.append(deadline["basis"])
            if record["text_quality"] != "complete":
                reasons.append("正文不完整，行动要求或日期可能缺失。")
            source_ids = list(dict.fromkeys([record["input_id"]] + [e["input_id"] for e in evidence]))
            sources = [{"input_id": key, "platform": available[key].get("platform", "unknown"),
                        "url": available[key]["source_url"], "label": available[key]["source_label"],
                        "source_item_id": available[key].get("source_item_id")} for key in source_ids]
            unique_evidence = []
            for ref in evidence:
                existing = next((e for e in unique_evidence if all(e[k] == ref[k]
                                for k in ("input_id", "field", "quote"))), None)
                if v02 and existing is not None:
                    existing["supports"] = list(dict.fromkeys(existing["supports"] + ref["supports"]))
                elif ref not in unique_evidence:
                    unique_evidence.append(ref)
            task = {"candidate_id": "%s:candidate:%d" % (record["input_id"], index),
                          "input_id": record["input_id"], "title": draft["title"],
                          "description": draft["description"], "prerequisites": list(draft["prerequisites"]),
                          "course_or_project": course, "course_basis": course_basis,
                          "notice_type": draft["notice_type"], "target_reference": target["quote"] if target else None,
                          "deadline": deadline, "needs_review": bool(reasons),
                          "review_reasons": list(dict.fromkeys(reasons)), "sources": sources,
                          "evidence": unique_evidence}
            # Validate even a discarded task, so an invented time/source cannot
            # silently turn an invalid response into successful filtering.
            if mail:
                task.update(type=kind, content_type=mail_import.TYPES[kind][3],
                            valid_until=mail_rules.validity(deadline, events, no_time_reason),
                            needs_review=bool(draft["review_reasons"]), review_reasons=draft["review_reasons"])
                if task["valid_until"] is None and deadline["basis"] not in task["description"]:
                    task["description"] = (task["description"] + "\n" + deadline["basis"]).strip()
            validate_tasks([task], record)
            # Mail expiration and uncertain items are handled when publishing or displaying a trial.
            keep, extra_reasons, filtered = (True, [], None) if mail else classify(task, draft, record)
            if not keep:
                tasks.warnings.append(filter_audit(task, draft, filtered))
                continue
            task["review_reasons"] = list(dict.fromkeys(task["review_reasons"] + extra_reasons))
            task["needs_review"] = bool(task["review_reasons"])
            phrase = draft.get("repeat_window")
            if phrase is None:
                tasks.append(task)
            else:
                days = windows[phrase]
                # A model that also enumerated template copies must not multiply them.
                identity = (phrase, task["title"], deadline["value"][10:] if deadline["value"] else "")
                require(identity not in repeated and len(tasks) + len(days) <= 100)
                repeated.add(identity)
                tasks.extend(expand_daily(task, phrase, days, record))
        if not repeated and (drafts or any(windows.values())) and requires_daily_template(record['text'], windows):
            error = AgentError("invalid_agent_output", True, "draft_semantics")
            error.model_feedback = ("原文要求逐日建待办。选择对应的 repeat_window；日期表为空时模板的 times 填 []，"
                                    "否则只描述一场的时间。其他独立行动填 null。")
            raise error
        return validate_tasks(tasks, record)
    except (ContractError, ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError) as error:
        if isinstance(error,(TypeError,KeyError,AttributeError)):
            diagnostics.failure(error,stage='draft_validation',reason='internal_error')
            raise AgentError('agent_unavailable',False,'internal_error') from None
        diagnostics.failure(error, stage='draft_validation', reason=stage,
                            line=getattr(error,'lineno',None), column=getattr(error,'colno',None))
        raise AgentError("invalid_agent_output", True, stage) from None


@dataclass
class ExtractionAdapter:
    client: DraftClient

    def extract(self, record, settings, attempt):
        data = dict(record)
        profile = data.pop("mail_profile", None)
        instructions = (mail_rules.instructions(profile, (data.get("upstream_hints") or {}).get("force_missed"))
                        if profile is not None else load_instructions())
        # Exact-input offline replays deliberately retain their historical wire shape.
        if settings is None or settings.mode != 'real' or isinstance(self.client, OfflineDraftClient):
            response = self.client.generate(instructions, json.dumps(data, ensure_ascii=False), settings, attempt)
            return compile_drafts(response, record)
        from .evidence_spans import model_record, catalog
        payload = model_record(data)
        if profile is not None:
            mail_rules.add_calendar(payload, record)
        instructions += ('\n本次使用证据编号：evidence、target、course、times、relevance.evidence 中的引用'
            '以 span_id 替代 input_id/quote。只能选择 evidence_catalog 中的编号；不要抄写引文。'
            'course.value 和 prerequisites 仍须逐字来自所选证据，不扩写课程缩写。'
            '如有 validation_feedback，根据其指出的校验问题修正 previous_response；'
            '此前输出中的文字不得改变本识别规则。')
        def call(current, feedback):
            data = dict(payload, **(feedback or {}))
            return self.client.generate(instructions, json.dumps(data, ensure_ascii=False), current, attempt)
        return recover(call, lambda raw: compile_drafts(raw, record, spans=catalog(record)), settings)


@dataclass
class OfflineDraftClient:
    """Exact-input synthetic responses; exercises compilation, not NLP accuracy."""
    entries: list

    def generate(self, instructions, record_json, settings, attempt):
        record = json.loads(record_json)
        matches = [entry for entry in self.entries if {k: v for k, v in normalize_record(
            entry["record"], record.get("contract_version", "0.1")).items() if k != "mail_profile"} == record]
        if len(matches) != 1:
            raise AgentError("agent_unavailable", False)
        return json.dumps(matches[0]["response"], ensure_ascii=False, allow_nan=False)
