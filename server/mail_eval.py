"""Replay mail-label/0.1 through the production filters and recognizer without mailbox or database access."""
import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import json
import logging
import os
from pathlib import Path

import recognition
import mail_profile
from contracts.recognition_errors import CATALOG, DEFAULTS, safe_schema_detail
from mail_admin import REASONS
from mail_filters import header_filter, model_text, sensitive_mail, sender_key
from mail_store import timestamp
from mail_tasks import due_at, item_timing, request_for, result_outcome, title_score


def pairs(expected, predicted):
    if len(expected) == len(predicted) == 1:
        return [(0, 0)]
    scores = sorted((-title_score(e["title"], p["title"]), i, j)
                    for i, e in enumerate(expected) for j, p in enumerate(predicted))
    used_e, used_p, matches = set(), set(), []
    for score, i, j in scores:
        if score > -0.4:
            break
        if i not in used_e and j not in used_p:
            used_e.add(i)
            used_p.add(j)
            matches.append((i, j))
    return matches


def instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("time zone required")
    return dt.timestamp()


def failure_group(reason, detail=None):
    if not isinstance(reason, str) or reason not in CATALOG:
        return "unclassified"
    detail = safe_schema_detail(detail)
    if reason == "draft_schema" and detail:
        fields = {"target", "course", "evidence", "times", "prerequisites", "title", "description", "excluded_types"}
        field = next((part for part in detail.get("instance_path", "").split("/") if part in fields), "draft")
        return "/".join((reason, field, detail["rule"]))
    return reason


def predict(mail, profile, now, admitted, *, failures=None):
    from app import ApiError
    h = mail["headers"]
    sender = sender_key(mail["sender_address"])
    header = dict(subject=mail["subject"], sender_name=mail["sender_name"], sender_address=sender,
                  sender_domain=sender.rpartition("@")[2], date=mail["received_at"], bulk=h["precedence"],
                  unsubscribe=h["list_unsubscribe"], auto=h["auto_submitted"], to_count=h["to_count"])
    reason, kind = header_filter(header, profile["types"], set())
    if reason or sensitive_mail(header, mail["body"]):
        return reason or "sensitive", []
    body, quality = model_text(mail["body"])
    req = request_for(mail["id"], header, body, quality, instant(mail["received_at"]), profile, kind)
    result = recognition.validate_result(req, recognition.recognize(req, ApiError, on_admitted=admitted))
    if result["status"] == "failed":
        if failures is not None:
            error = next(iter(result["errors"]), {})
            failures[failure_group((error.get("failure") or {}).get("reason"), error.get("diagnostic"))] += 1
        return "failed", []
    items = []
    for c in result["tasks"]:
        draft, _ = recognition.candidate_draft(c, req["records"][0], "邮箱")
        items.append(dict(title=c["title"], type=c["type"], due=timestamp(due_at(draft["due"])), needs_review=c["needs_review"],
                          evidence=[ref["quote"] for ref in c["evidence"]],
                          **item_timing(c, draft, now)))
    reason, _ = result_outcome(result, sum(i["expired"] for i in items))
    return reason, items


def evaluate(dataset, details=False, *, failure_summary=False):
    if dataset["source"] == "real" and details:
        raise ValueError("real_details")
    if dataset["format"] != "mail-label/0.1" or dataset["source"] not in ("synthetic", "real"):
        raise ValueError("dataset format")
    profile = mail_profile.merge(mail_profile.empty(), dataset["profile"])
    now = instant(dataset["reference_time"])
    counts, reasons, report = Counter(), dict.fromkeys(REASONS, 0), []
    failures = Counter()
    for mail in dataset["mails"]:
        if mail.get("labelled") is False:
            continue
        expected = mail["expected"]["items"]
        def admitted():
            counts["model_calls"] += 1
            counts["sensitive_to_ai"] += int(mail["expected"]["reason"] == "sensitive")
        try:
            reason, predicted = predict(mail, profile, now, admitted, **({"failures": failures} if failure_summary else {}))
        except Exception as error:
            if failure_summary:
                diagnostic = getattr(error, "diagnostic", None) or DEFAULTS.get(getattr(error, "code", None))
                failures[failure_group(diagnostic)] += 1
            reason, predicted = "failed", []
        reasons[reason] += 1
        matches = pairs(expected, predicted)
        paired_indices = {j for _, j in matches}
        visible_extras = sum(not p["expired"] for j, p in enumerate(predicted) if j not in paired_indices)
        counts["visible_extras"] += visible_extras
        counts["positive"] += bool(expected)
        counts["missed"] += len(matches) < len(expected)
        counts["excess"] += len(matches) + visible_extras > len(expected)
        counts["predicted"] += len(predicted)
        counts["paired"] += len(matches)
        counts["review"] += sum(p["needs_review"] for p in predicted)
        for i, j in matches:
            e, p = expected[i], predicted[j]
            counts["typed"] += e["type"] == p["type"]
            counts["expiry_errors"] += e["expired"] != p["expired"] or (e["valid_until"] is not None and p["valid_until"] is None)
            if e["due"] is not None or e["valid_until"] is not None:
                empty = p["due"] is None and p["valid_until"] is None
                counts["timed_pairs"] += 1
                counts["time_missing"] += empty
                if any(fragment in quote for fragment in e.get("time_evidence", []) for quote in p["evidence"]):
                    counts["timed_citations"] += 1
                    counts["cited_time_missing"] += empty
        if details:
            report.append(dict(id=mail["id"], expected=expected, predicted=predicted, pairs=matches))
    def rate(n, d):
        return n / d if d else None
    n, paired = counts["predicted"], counts["paired"]
    extras = counts["visible_extras"]
    result = dict(mails=sum(reasons.values()), positive_mails=counts["positive"], predicted_items=n, paired_items=paired,
                  missed_rate=rate(counts["missed"], counts["positive"]), false_add_rate=rate(extras, paired + extras),
                  type_accuracy=rate(counts["typed"], paired), expiration_error_rate=rate(counts["expiry_errors"], paired),
                  needs_review_rate=rate(counts["review"], n), excess_split_rate=rate(counts["excess"], sum(reasons.values())),
                  sensitive_to_ai=counts["sensitive_to_ai"], model_calls=counts["model_calls"], by_reason=reasons)
    result["explicit_time"] = dict(paired=counts["timed_pairs"], both_empty=counts["time_missing"],
                                   rate=rate(counts["time_missing"], counts["timed_pairs"]),
                                   cited=counts["timed_citations"], cited_both_empty=counts["cited_time_missing"],
                                   cited_rate=rate(counts["cited_time_missing"], counts["timed_citations"]))
    if details:
        result["details"] = report
    if failure_summary:
        result["failure_summary"] = dict(failures)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="按 mail-label/0.1 数据集评测邮箱识别。")
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--details", action="store_true", help="仅合成数据可输出逐封配对结果")
    parser.add_argument("--failure-summary", action="store_true", help="仅汇总公开错误类别和校验字段，不输出逐封信息")
    args = parser.parse_args(argv)
    level = logging.root.manager.disable
    try:
        dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
        if args.details and dataset.get("source") == "real":
            print(json.dumps({"error": "真实数据集禁止 --details"}, ensure_ascii=False))
            return 2
        logging.disable(logging.CRITICAL)
        with open(os.devnull, "w") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
            result = evaluate(dataset, args.details, failure_summary=args.failure_summary)
    except Exception:
        print(json.dumps({"error": "无法读取数据集或执行评测"}, ensure_ascii=False))
        return 1
    finally:
        logging.disable(level)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(result["by_reason"]["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
