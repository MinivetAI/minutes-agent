"""LLM part of the grouped dimension recheck for one product.

Ported from minutes-catalog-intel ``v2/dimension_recheck_grouped.py`` (version
grouped-evidence-v6) and the atomic helpers of ``v2/dimension_recheck.py``.

The caller sends the review packet and the atomic questions. ``ask(instruction,
guide, payload)`` makes one LLM call and returns the validated guide. This module
runs:

1. One question per dimension group, with a verbatim quote for every value.
2. An atomic follow-up for each unselected value that the product text names.
3. A blind verifier that judges each yes or no from its quote only.

It returns the answers by question key. The caller merges them with the earlier
dimensions and the business rules. This module is independent of vertical names
and product brands.
"""

import asyncio
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from prompts import DIMENSION_RECHECK, DIMENSION_RECHECK_FOLLOW_UP, DIMENSION_RECHECK_VERIFY

VERSION = 'grouped-evidence-v6'
MAX_VALUES_PER_GROUP = 80


def normalized(text):
    return re.sub(r'\s+', ' ', str(text)).strip().casefold()


def make_sources(product):
    sources = {}

    def add(label, text, kind='text'):
        if text and str(text).strip():
            sources[f's{len(sources):03d}'] = {'label': label, 'text': str(text), 'kind': kind}
    for k, v in product['product_identity'].items():
        add('identity.' + k, v, 'taxonomy' if k.startswith('analytic_') else 'text')
    add('product_description', product.get('product_description'))
    for k, v in product.get('catalog', {}).items():
        if k != 'key_spec' or v != 'no data':
            add('catalog.' + k, v)
    for k in ['product_paragraph', 'intent_paragraph', 'context_paragraph']:
        add('crawl.' + k, product.get('crawl', {}).get(k), 'context' if k != 'product_paragraph' else 'text')
    # Keep earlier machine labels out of model evidence. The caller merges them.
    return sources


def answer_type(question, sources):
    class EvidenceAnswer(BaseModel):
        model_config = ConfigDict(extra='forbid')
        source_id: Literal[tuple(['none', *sources])]
        quote: str = Field(max_length=1200)
        answer: Literal['yes', 'no', 'unknown']

        @model_validator(mode='after')
        def check_evidence(self):
            if self.source_id == 'none':
                if self.quote or self.answer != 'unknown':
                    raise ValueError('No evidence requires unknown and an empty quote.')
                return self
            source = sources[self.source_id]
            if not normalized(self.quote) or normalized(self.quote) not in normalized(source['text']):
                raise ValueError('Quote must be a verbatim span from the selected source.')
            if self.answer != 'unknown':
                if source['kind'] in {'prior', 'taxonomy'}:
                    raise ValueError('Prior signals or taxonomy alone require unknown.')
                if source['kind'] == 'context' and not question['allow_observable_form']:
                    raise ValueError('Buying context cannot establish this product claim.')
            return self
    return EvidenceAnswer


async def review_questions(ask, product, questions, *, batch_size=12):
    """Atomic questions. Keep valid answers. Repair only invalid keys with the actual errors."""
    sources = make_sources(product)
    answers, attempts, failures = {}, [], {}
    keys = list(questions)
    for offset in range(0, len(keys), batch_size):
        pending = {k: questions[k] for k in keys[offset:offset + batch_size]}
        feedback = {}
        for attempt in range(3):
            # The LLM client repairs the JSON shape. Evidence repair is per key below.
            class Shape(BaseModel):
                model_config = ConfigDict(extra='forbid')
                source_id: Literal[tuple(['none', *sources])]
                quote: str = Field(max_length=1200)
                answer: Literal['yes', 'no', 'unknown']
            guide = create_model('EvidenceBatch', __config__=ConfigDict(extra='forbid'),
                                 **{k: (Shape, ...) for k in pending})
            payload = {'sources': sources, 'questions': pending, 'correction_feedback': feedback}
            try:
                data = (await ask(DIMENSION_RECHECK_FOLLOW_UP, guide, json.dumps(payload, ensure_ascii=False))).model_dump()
                next_pending, next_feedback = {}, {}
                for key, question in pending.items():
                    try:
                        answers[key] = answer_type(question, sources).model_validate(data[key]).model_dump()
                    except Exception as exc:
                        next_pending[key] = question
                        next_feedback[key] = {'error': str(exc), 'previous_answer': data[key]}
                attempts.append({'keys': list(pending), 'attempt': attempt + 1,
                                 'result': 'valid' if not next_pending else 'partial', 'errors': next_feedback})
                pending, feedback = next_pending, next_feedback
                if not pending:
                    break
                if attempt == 2:
                    for key in pending:
                        failures[key] = feedback[key]
                        answers[key] = {'source_id': 'none', 'quote': '', 'answer': 'unknown'}
            except Exception as exc:
                # The LLM client can reject the complete response. Use only failed keys
                # on a targeted call when its ValidationError exposes parsed input.
                invalid = getattr(exc, 'validation_error', None) or exc
                if hasattr(invalid, 'errors'):
                    for error in invalid.errors():
                        key = error['loc'][0] if error['loc'] else None
                        if key in pending:
                            feedback[key] = {'error': error['msg'], 'previous_answer': error.get('input')}
                if not feedback:
                    feedback = {'batch_error': str(exc)[:2500]}
                attempts.append({'keys': list(pending), 'attempt': attempt + 1, 'result': 'invalid',
                                 'error': str(exc)[:4000]})
                if attempt == 2:
                    for key in pending:
                        failures[key] = feedback.get(key, feedback)
                        answers[key] = {'source_id': 'none', 'quote': '', 'answer': 'unknown'}
                else:
                    await asyncio.sleep(1)
    return {'product_id': product['product_id'], 'answers': answers, 'sources': sources,
            'attempts': attempts, 'technical_failures': failures}


def make_groups(questions, max_values=MAX_VALUES_PER_GROUP):
    """Inputs: atomic questions. Outputs: one group per Boolean or valued dimension
    (a long value list is split into parts), with the atomic key of each value."""
    by_dimension = {}
    for key, q in questions.items():
        by_dimension.setdefault(q['dimension_id'], []).append((key, q))
    groups = {}
    for dimension, items in by_dimension.items():
        first = items[0][1]
        parts = [items] if first['is_boolean'] else [items[i:i + max_values] for i in range(0, len(items), max_values)]
        for part in parts:
            groups[f'g{len(groups):03d}'] = {
                'dimension_id': dimension, 'is_boolean': first['is_boolean'], 'definition': first['definition'],
                'allow_observable_form': first['allow_observable_form'],
                'keys': {q['value']: k for k, q in part}}
    return groups


def group_prompt(group):
    view = {'dimension_id': group['dimension_id'], 'definition': group['definition'],
            'allow_observable_form': group['allow_observable_form']}
    if not group['is_boolean']:
        view['approved_values'] = list(group['keys'])
    return view


def group_model(name, group, sources):
    evidence_sources = Literal[tuple(sources)] if sources else Literal['none']
    if group['is_boolean']:
        return create_model(name, __config__=ConfigDict(extra='forbid'),
                            source_id=(Literal[tuple(['none', *sources])], ...),
                            quote=(str, Field(max_length=1200)), answer=(Literal['yes', 'no', 'unknown'], ...))
    entry = create_model(name + 'Value', __config__=ConfigDict(extra='forbid'),
                         value=(Literal[tuple(group['keys'])], ...), source_id=(evidence_sources, ...),
                         quote=(str, Field(max_length=1200)))
    return create_model(name, __config__=ConfigDict(extra='forbid'),
                        selected=(list[entry], ...), contradicted=(list[entry], ...),
                        status=(Literal['applies', 'not_applicable', 'unknown'], ...))


def repair_quote(item, sources, terms=()):
    """Inputs: one evidence item. Outputs: the item with a verbatim quote and the
    repair applied. A quote that joins spans with an ellipsis keeps the span that
    names the value (else the longest span). A quote from the wrong source moves to
    the first product-text source that contains it, else the first source that
    contains it. Other items are returned unchanged."""
    source_id, quote = item.get('source_id'), item.get('quote') or ''

    def contains(sid, text):
        return sid in sources and normalized(text) in normalized(sources[sid]['text'])
    notes = []
    if source_id == 'none' or not quote or contains(source_id, quote):
        return item, None
    parts = [x.strip(' .,;') for x in re.split(r'\.\.\.|…', quote) if x.strip(' .,;')]
    if len(parts) > 1:
        named = [x for x in parts if any(t in re.sub(r'[\s_\-]+', ' ', x).casefold() for t in terms)]
        quote = max(named or parts, key=len)
        notes.append('ellipsis_span')
    if not contains(source_id, quote):
        matches = [sid for sid in sources if contains(sid, quote)]
        if matches:
            source_id = next((sid for sid in matches if sources[sid]['kind'] == 'text'), matches[0])
            notes.append('source_id')
    return dict(item, source_id=source_id, quote=quote), (','.join(notes) or None)


def scan_terms(question):
    terms = [question['value'], *question.get('aliases', [])]
    return [re.sub(r'[\s_\-]+', ' ', str(t)).strip().casefold() for t in terms if t]


def expand_group(group, data, questions, sources, lenient=False):
    """Inputs: one validated group response. Outputs: atomic answers by key.
    Raises ValueError with all evidence errors of this group. With lenient (the
    final attempt), an entry with invalid evidence becomes unknown with the error
    recorded, and the status check is skipped (status is audit-only)."""
    if group['is_boolean']:
        key = group['keys'][None]
        data, note = repair_quote(data, sources)
        try:
            answer = answer_type(questions[key], sources).model_validate(data).model_dump()
        except Exception as exc:
            if not lenient:
                raise
            return {key: {'source_id': 'none', 'quote': '', 'answer': 'unknown',
                          'evidence_rejected': {'proposed': data, 'error': str(exc)[:500]}}}
        return {key: dict(answer, quote_repair=note) if note else answer}
    errors, answers = [], {}
    seen = {}
    for verdict, entries in (('yes', data['selected']), ('no', data['contradicted'])):
        for item in entries:
            if item['value'] in seen:
                errors.append(f"Value {item['value']} is listed more than once.")
                continue
            seen[item['value']] = verdict
            key = group['keys'][item['value']]
            item, note = repair_quote(item, sources, scan_terms(questions[key]))
            try:
                answers[key] = answer_type(questions[key], sources).model_validate(
                    {'source_id': item['source_id'], 'quote': item['quote'], 'answer': verdict}).model_dump()
                if note:
                    answers[key]['quote_repair'] = note
            except Exception as exc:
                if lenient:
                    answers[key] = {'source_id': 'none', 'quote': '', 'answer': 'unknown',
                                    'evidence_rejected': {'proposed': dict(item, answer=verdict),
                                                          'error': str(exc)[:500]}}
                else:
                    errors.append(f"{item['value']}: {exc}")
    if not lenient and (data['status'] == 'applies') != bool(data['selected']):
        errors.append('status must be applies exactly when selected is not empty.')
    if errors:
        raise ValueError(' | '.join(errors))
    for value, key in group['keys'].items():
        answers.setdefault(key, {'source_id': 'none', 'quote': '', 'answer': 'unknown'})
    return answers


def named_in_text(question, sources):
    """True when an evidence source names the value or an alias as whole words."""
    kinds = {'text', 'context'} if question['allow_observable_form'] else {'text'}
    for source in sources.values():
        if source['kind'] not in kinds:
            continue
        text = re.sub(r'[\s_\-]+', ' ', source['text']).casefold()
        if any(re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', text) for term in scan_terms(question)):
            return True
    return False


async def review_groups(ask, product, questions, *, batch_size=12):
    """Keep valid groups. Repair only invalid groups with the actual errors."""
    sources = make_sources(product)
    groups = make_groups(questions)
    answers, attempts, failures, raw = {}, [], {}, {}
    keys = list(groups)
    for offset in range(0, len(keys), batch_size):
        pending = {k: groups[k] for k in keys[offset:offset + batch_size]}
        feedback = {}
        for attempt in range(3):
            guide = create_model('GroupBatch', __config__=ConfigDict(extra='forbid'),
                                 **{k: (group_model('G' + k, g, sources), ...) for k, g in pending.items()})
            payload = {'sources': sources, 'groups': {k: group_prompt(g) for k, g in pending.items()},
                       'correction_feedback': feedback}
            try:
                data = (await ask(DIMENSION_RECHECK, guide, json.dumps(payload, ensure_ascii=False))).model_dump()
                next_pending, next_feedback = {}, {}
                for key, group in pending.items():
                    try:
                        answers.update(expand_group(group, data[key], questions, sources, lenient=attempt == 2))
                        raw[key] = data[key]
                    except Exception as exc:
                        next_pending[key] = group
                        next_feedback[key] = {'error': str(exc)[:2500], 'previous_answer': data[key]}
                attempts.append({'groups': list(pending), 'attempt': attempt + 1,
                                 'result': 'valid' if not next_pending else 'partial', 'errors': next_feedback})
                pending, feedback = next_pending, next_feedback
                if not pending:
                    break
            except Exception as exc:
                invalid = getattr(exc, 'validation_error', None) or exc
                if hasattr(invalid, 'errors'):
                    for error in invalid.errors():
                        key = error['loc'][0] if error['loc'] else None
                        if key in pending:
                            feedback[key] = {'error': error['msg'], 'previous_answer': error.get('input')}
                if not feedback:
                    feedback = {'batch_error': str(exc)[:2500]}
                attempts.append({'groups': list(pending), 'attempt': attempt + 1, 'result': 'invalid',
                                 'error': str(exc)[:4000]})
                if attempt < 2:
                    await asyncio.sleep(1)
            if attempt == 2 and pending:
                for key, group in pending.items():
                    for qkey in group['keys'].values():
                        failures[qkey] = feedback.get(key, feedback)
                        answers[qkey] = {'source_id': 'none', 'quote': '', 'answer': 'unknown'}
    return {'product_id': product['product_id'], 'answers': answers, 'sources': sources, 'groups': raw,
            'attempts': attempts, 'technical_failures': failures, 'version': VERSION}


async def follow_up_named_values(ask, product, questions, result):
    """Ask atomic questions only for unselected values that the text names.
    The follow-up only adds recall: a key it cannot settle stays unknown, and the
    error is kept in followup_rejections, not in technical_failures."""
    flagged = {k: q for k, q in questions.items()
               if not q['is_boolean'] and k not in result['technical_failures']
               and result['answers'][k]['answer'] == 'unknown' and named_in_text(q, result['sources'])}
    result['scan_followups'] = list(flagged)
    if not flagged:
        return result
    follow = await review_questions(ask, product, flagged)
    result['answers'].update(follow['answers'])
    result['followup_rejections'] = follow['technical_failures']
    result['attempts'].extend({'phase': 'scan_followup', **a} for a in follow['attempts'])
    return result


async def verify_blind(ask, product, questions, result, *, batch_size=12):
    """Keep a yes or no only when an independent judgment of its quote agrees."""
    selected = [k for k, q in questions.items() if result['answers'][k]['answer'] != 'unknown']
    verified = {}
    for offset in range(0, len(selected), batch_size):
        keys = selected[offset:offset + batch_size]
        guide = create_model('BlindVerdicts', __config__=ConfigDict(extra='forbid'),
                             **{k: (Literal['yes', 'no', 'insufficient'], ...) for k in keys})
        payload = {}
        for k in keys:
            q, answer = questions[k], result['answers'][k]
            payload[k] = {'dimension_id': q['dimension_id'], 'definition': q['definition'],
                          'value': q['value'], 'is_boolean': q['is_boolean'],
                          'allow_observable_form': q['allow_observable_form'], 'quote': answer['quote'],
                          'source': result['sources'][answer['source_id']]}
        try:
            verified.update((await ask(DIMENSION_RECHECK_VERIFY, guide, json.dumps(payload, ensure_ascii=False))).model_dump())
        except Exception as exc:
            result['attempts'].append({'phase': 'verification', 'error': str(exc)[:2000]})
            result['technical_failures'].update({k: {'phase': 'verification', 'error': str(exc)[:2000]} for k in keys})
            verified.update({k: 'insufficient' for k in keys})
    result['verification'] = verified
    for key, verdict in verified.items():
        answer = result['answers'][key]
        if verdict != answer['answer']:
            answer['proposed_answer'] = answer['answer']
            answer['answer'] = 'unknown'
    return result


async def review_product(ask, product, questions, *, batch_size=12):
    """Inputs: ``ask(instruction, guide, payload)``, the review packet, and the atomic
    questions. Outputs: answers by question key, with the sources, attempts,
    verification, and technical failures."""
    result = await review_groups(ask, product, questions, batch_size=batch_size)
    result = await follow_up_named_values(ask, product, questions, result)
    return await verify_blind(ask, product, questions, result)
