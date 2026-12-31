"""
Centralized visit outcome identification and analytics eligibility evaluation.

Provides a single, fault-tolerant source of truth for determining whether a
finished visit counts as a qualifying visit in performance analytics and reports:

- Explicit successful answer  -> state='successful',   eligibility='counted'      (COUNTED)
- Explicit unsuccessful answer -> state='unsuccessful', eligibility='unsuccessful' (EXCLUDED)
- Historical is_successful=False with empty answers (backfilled via migration) -> eligibility='unsuccessful' (EXCLUDED)
- Missing question / missing answer -> state='missing', eligibility='unknown'     (COUNTED - preserves existing behavior)
- Invalid / unrecognized answer or unexpected error -> state='invalid', eligibility='unknown' (COUNTED - preserves existing behavior)
"""

import logging

logger = logging.getLogger(__name__)

OUTCOME_SYSTEM_KEY = 'visit_outcome'

STATE_SUCCESSFUL = 'successful'
STATE_UNSUCCESSFUL = 'unsuccessful'
STATE_MISSING = 'missing'
STATE_INVALID = 'invalid'

ELIGIBILITY_COUNTED = 'counted'
ELIGIBILITY_UNSUCCESSFUL = 'unsuccessful'
ELIGIBILITY_UNKNOWN = 'unknown'

_CANONICAL_UNSUCCESSFUL_TOKENS = {
    'unsuccessful',
    'زيارة غير ناجحة',
    'زيارة غير ناجحة (unsuccessful)',
    'زياره غير ناجحه',
    'زياره غير ناجحه (unsuccessful)',
    'غير ناجحة',
    'غير ناجحه',
}

_CANONICAL_SUCCESSFUL_TOKENS = {
    'successful',
    'زيارة ناجحة',
    'زيارة ناجحة (successful)',
    'زياره ناجحه',
    'زياره ناجحه (successful)',
    'ناجحة',
    'ناجحه',
}


def _norm(value) -> str:
    return ' '.join(str(value).strip().lower().split())


def question_has_outcome_options(options) -> bool:
    """Return True if options list contains canonical 'successful' and 'unsuccessful' values."""
    if not isinstance(options, (list, tuple)):
        return False
    values = set()
    for opt in options:
        if isinstance(opt, dict):
            v = _norm(opt.get('value', ''))
            if v:
                values.add(v)
    return 'successful' in values and 'unsuccessful' in values


def is_outcome_question(question) -> bool:
    """
    Identify whether a VisitTemplateQuestion represents the visit outcome question.
    Hierarchy:
    1. Explicit stable identifier: system_key == 'visit_outcome'
    2. Structural option match: single_choice with both 'successful' & 'unsuccessful' option values
    3. Text fallback: single_choice with Arabic 'نتيجة الزيارة' or English 'visit outcome'
    """
    if question is None:
        return False
    try:
        if getattr(question, 'system_key', '') == OUTCOME_SYSTEM_KEY:
            return True
        q_type = getattr(question, 'question_type', '')
        if q_type != 'single_choice':
            return False
        if question_has_outcome_options(getattr(question, 'options', None)):
            return True
        text_ar = _norm(getattr(question, 'text_ar', '') or '')
        text_en = _norm(getattr(question, 'text_en', '') or '')
        if 'نتيجة الزيارة' in text_ar or 'نتيجه الزياره' in text_ar or 'visit outcome' in text_en:
            return True
    except Exception as exc:
        logger.warning("is_outcome_question evaluation error for question=%r: %s", getattr(question, 'pk', None), exc)
    return False


def find_outcome_question(template=None, questions=None):
    """
    Locate the outcome VisitTemplateQuestion for a template (or preloaded questions iterable).
    Prioritizes explicit system_key, then structural options match, then text fallback.
    """
    try:
        if questions is None:
            if template is None:
                return None
            q_list = list(template.questions.all().order_by('order', 'id'))
        else:
            q_list = list(questions)

        # Pass 1: explicit stable system_key
        for q in q_list:
            if getattr(q, 'system_key', '') == OUTCOME_SYSTEM_KEY:
                return q

        # Pass 2: structural single_choice with successful & unsuccessful values
        for q in q_list:
            if getattr(q, 'question_type', '') == 'single_choice' and question_has_outcome_options(getattr(q, 'options', None)):
                return q

        # Pass 3: text fallback
        for q in q_list:
            if is_outcome_question(q):
                return q
    except Exception as exc:
        logger.warning("find_outcome_question failed for template=%r: %s", getattr(template, 'pk', None), exc)
    return None


def evaluate_visit_outcome_answer(raw_answer, question_options=None) -> str:
    """
    Evaluate a raw questionnaire answer for the outcome question.
    Returns one of: 'successful', 'unsuccessful', 'missing', 'invalid'.
    Never raises; unexpected errors are logged and return 'invalid'.
    """
    try:
        if raw_answer is None:
            return STATE_MISSING
        if not isinstance(raw_answer, str):
            return STATE_INVALID
        token = _norm(raw_answer)
        if not token:
            return STATE_MISSING

        # Build dynamic option label sets if question_options are provided
        unsuccessful_tokens = set(_CANONICAL_UNSUCCESSFUL_TOKENS)
        successful_tokens = set(_CANONICAL_SUCCESSFUL_TOKENS)

        if isinstance(question_options, (list, tuple)):
            for opt in question_options:
                if not isinstance(opt, dict):
                    continue
                val = _norm(opt.get('value', ''))
                lbl_ar = _norm(opt.get('text_ar') or opt.get('label') or '')
                lbl_en = _norm(opt.get('text_en', ''))
                if val == 'unsuccessful':
                    if lbl_ar:
                        unsuccessful_tokens.add(lbl_ar)
                    if lbl_en:
                        unsuccessful_tokens.add(lbl_en)
                elif val == 'successful':
                    if lbl_ar:
                        successful_tokens.add(lbl_ar)
                    if lbl_en:
                        successful_tokens.add(lbl_en)

        # Check unsuccessful FIRST so 'unsuccessful' / 'غير ناجحة' never matches 'successful' / 'ناجحة'
        if token in unsuccessful_tokens:
            return STATE_UNSUCCESSFUL
        if token in successful_tokens:
            return STATE_SUCCESSFUL

        return STATE_INVALID
    except Exception as exc:
        logger.warning("evaluate_visit_outcome_answer unexpected error for raw_answer=%r: %s", raw_answer, exc)
        return STATE_INVALID


def evaluate_visit_outcome(visit, questions=None):
    """
    Evaluate a Visit instance's questionnaire answer for the outcome question.
    Returns (answer_state, outcome_eligibility):
      - ('successful', 'counted')
      - ('unsuccessful', 'unsuccessful')
      - ('missing', 'unknown')
      - ('invalid', 'unknown')
    """
    try:
        answers = getattr(visit, 'questionnaire_answers', None)
        if not answers or not isinstance(answers, dict):
            return STATE_MISSING, ELIGIBILITY_UNKNOWN

        template = getattr(visit, 'template', None)
        outcome_q = find_outcome_question(template=template, questions=questions)
        if outcome_q is None:
            return STATE_MISSING, ELIGIBILITY_UNKNOWN

        q_key = str(outcome_q.id)
        if q_key not in answers:
            return STATE_MISSING, ELIGIBILITY_UNKNOWN

        state = evaluate_visit_outcome_answer(answers.get(q_key), question_options=getattr(outcome_q, 'options', None))
        if state == STATE_SUCCESSFUL:
            return STATE_SUCCESSFUL, ELIGIBILITY_COUNTED
        if state == STATE_UNSUCCESSFUL:
            return STATE_UNSUCCESSFUL, ELIGIBILITY_UNSUCCESSFUL
        return state, ELIGIBILITY_UNKNOWN
    except Exception as exc:
        logger.warning("evaluate_visit_outcome unexpected error for visit=%r: %s", getattr(visit, 'pk', None), exc)
        return STATE_INVALID, ELIGIBILITY_UNKNOWN


def sync_visit_outcome_fields(visit, questions=None):
    """
    Synchronize visit.outcome_eligibility (and visit.is_successful when answer is valid)
    from the visit's questionnaire answers. Safe against missing/invalid answers and errors.
    """
    state, eligibility = evaluate_visit_outcome(visit, questions=questions)
    visit.outcome_eligibility = eligibility
    if state == STATE_SUCCESSFUL:
        visit.is_successful = True
    elif state == STATE_UNSUCCESSFUL:
        visit.is_successful = False
    return state, eligibility
