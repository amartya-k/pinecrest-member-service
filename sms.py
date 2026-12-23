"""Internal Quillon review file. Never transmits data to a vendor."""

import re


def destination(value):
    if not isinstance(value, str):
        return None
    number = re.sub(r"[ ().-]", "", value.strip())
    if re.fullmatch(r"(?:\+?1)?[2-9][0-9]{2}[2-9][0-9]{6}", number):
        return "+1" + number[-10:]
    return None


def export_rows(records):
    from collections import Counter

    rows = []
    excluded = Counter()
    for raw, prefs, death, gaps, language in records:
        phone = destination(raw)
        if death is not None:
            excluded["deceased"] += 1
        elif not prefs or prefs.get("do_not_contact") is not False:
            excluded["blocked_or_unknown"] += 1
        elif prefs.get("sms") is not True:
            excluded["no_sms_consent"] += 1
        elif not phone:
            excluded["invalid_phone"] += 1
        elif not gaps:
            excluded["no_open_gaps"] += 1
        else:
            rows.append(
                dict(
                    phone=phone,
                    language="es" if language == "es" else "en",
                    template_code="GENERIC_REMINDER",
                )
            )
    return rows, dict(excluded)
