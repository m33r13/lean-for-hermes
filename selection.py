"""Locate one host prompt, then edit only its verified Skills guidance."""
from hashlib import sha256
import re

HEADING = '## Skills\n'
START = '<available_skills>\n'
END = '\n</available_skills>'
GUIDANCE = ('Skills are available when useful. Use your judgment. '
            'Respect explicit user requests and exclusions.\n\n')
# Match complete instructions, not just topic words. The host can omit
# individual explanations and upkeep lines, or name different basic tools.
SCAN = re.compile(r'(?:before replying|before answering|when planning)[,:] scan the skills below[.!]')
LOAD = re.compile(r'(?:if a skill matches(?: or is even partially relevant to your task)?, )?'
                  r'you (?:must|(?:should )?always|are required to) load (?:a match|it) '
                  r'with skill_view\(name\)(?: and follow its instructions)?[.!]?')
EXPLANATIONS = (
    re.compile(r"err on the side of loading — it is always better to have context you don't need "
               r'than to miss critical steps, pitfalls, or established workflows[.!]'),
    re.compile(r'skills contain specialized knowledge — api endpoints, tool-specific commands, '
               r'and proven workflows that outperform general-purpose approaches[.!]'),
    re.compile(r'load the skill even if you think you could handle the task with basic tools '
               r'like (?:web_search or )?terminal[.!]'),
    re.compile(r"skills also encode the user's preferred approach, conventions, and quality standards "
               r'for tasks like code review, planning, and testing — load them even for tasks you '
               r'already know how to do, because the skill defines how it should be done here[.!]'),
)
UPKEEP = (
    re.compile(r"if a skill has issues, fix it with skill_manage\(action='patch'\)[.!]?"),
    re.compile(r'after difficult/iterative tasks, offer to save as a skill[.!]?'
               r'(?: if a skill you loaded was missing steps, had wrong commands, or needed pitfalls '
               r'you discovered, update it before finishing[.!]?)?'),
)
# Match just one standalone instruction, never a following sentence or section.
FOOTER = re.compile(r'(?:only proceed|proceed only) without loading a skill if '
                    r'(?:genuinely )?none are relevant(?: to the task)?[.!]?', re.I)


def digest(text):
    return sha256(text.encode('utf8')).digest()


def privileged(item):
    return isinstance(item, dict) and item.get('role') in ('developer', 'system')


def request_head(items):
    """Only skip well-formed leading Responses compaction checkpoints."""
    if not isinstance(items, list):
        return None
    checkpoints = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return None
        if item.get('type') != 'compaction':
            if (set(item) != {'type', 'role', 'content'} or item['type'] != 'message'
                    or item['role'] != 'developer' or not isinstance(item['content'], list)
                    or len(item['content']) != 1 or (index + 1 < len(items) and privileged(items[index + 1]))):
                return None
            block = item['content'][0]
            if (not isinstance(block, dict) or set(block) != {'type', 'text'} or block['type'] != 'input_text'
                    or not isinstance(block['text'], str) or not block['text']):
                return None
            return index, tuple(checkpoints), block['text']
        if set(item) != {'type', 'encrypted_content'}:
            return None
        blob = item['encrypted_content']
        if not isinstance(blob, str) or not blob.strip():
            return None
        checkpoints.append(digest(blob))
    return None


def text_slot(value, path, marker):
    if isinstance(value, str) and value:
        return path, marker, value
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(p, dict) and p.get('type') == 'text'
               and set(p) <= {'type', 'text', 'cache_control'}
               and isinstance(p.get('text'), str) and p['text'] for p in value):
        return None
    if len(value) == 1:
        return (*path, 0, 'text'), marker, value[0]['text']
    # Hermes can split the cached prompt into static and per-session text blocks.
    lengths = tuple(len(p['text']) for p in value)
    return path, (*marker, lengths), ''.join(p['text'] for p in value)


def locate(request, mode):
    """Return the prompt path, prefix identity and text. Never search the transcript."""
    if not isinstance(request, dict):
        return None
    if mode == 'codex_responses':
        items = request.get('input')
        if 'messages' in request or 'system' in request or not isinstance(items, list) or not items:
            return None
        if 'instructions' in request:
            if not isinstance(items[0], dict) or items[0].get('role') != 'user':
                return None
            return text_slot(request['instructions'], ('instructions',), ())
        head = request_head(items)
        if head:
            index, checkpoints, text = head
            return ('input', index, 'content', 0, 'text'), checkpoints, text
        return None
    items = request.get('messages')
    if ('input' in request or 'instructions' in request or not isinstance(items, list)
            or not items or not isinstance(items[0], dict)):
        return None
    if mode == 'anthropic_messages' and items[0].get('role') == 'user':
        return text_slot(request.get('system'), ('system',), ())
    if (mode == 'chat_completions' and 'system' not in request and privileged(items[0])
            and not (len(items) > 1 and privileged(items[1]))):
        return text_slot(items[0].get('content'), ('messages', 0, 'content'), (items[0]['role'],))
    return None


def replace_at(value, path, text):
    """Copy only the dicts and lists along the verified path."""
    if not path:
        return text
    result = value.copy()
    key = path[0]
    result[key] = replace_at(value[key], path[1:], text)
    return result


def skills_span(text):
    """Recognize one Skills section, without pinning its prose to a host release."""
    if any(text.count(token) != 1 for token in (HEADING, '<available_skills>', '</available_skills>')):
        return None
    begin = text.index(HEADING)
    catalog = text.find(START, begin)
    end = text.find(END, catalog)
    if (begin and not text[:begin].endswith('\n\n')) or catalog < 0 or end < 0:
        return None
    if text[catalog - 1] != '\n' or not text[catalog + len(START):end].strip():
        return None
    # Only consume the load instruction and optional skill upkeep lines. An
    # extra policy or an unfamiliar block should leave the entire request alone.
    lines = [' '.join(line.split()).lower() for line in text[begin + len(HEADING):catalog].splitlines()
             if line.strip()]
    if not lines:
        return None
    loading = re.split(r'(?<=[.!?]) +', lines[0])
    if len(loading) < 2 or not SCAN.fullmatch(loading[0]) or not LOAD.fullmatch(loading[1]):
        return None
    for parts, patterns in ((loading[2:], EXPLANATIONS), (lines[1:], UPKEEP)):
        index = 0
        for pattern in patterns:
            if index < len(parts) and pattern.fullmatch(parts[index]):
                index += 1
        if index != len(parts):
            return None
    stop = end + len(END)
    tail = text[stop:]
    if tail and not tail.startswith('\n'):
        return None
    # A host may omit the footer. Do not drop the next section or a hidden-skills note.
    content = tail.lstrip()
    first, _, rest = content.partition('\n')
    normalized = ' '.join(first.split())
    if FOOTER.fullmatch(normalized):
        # Without punctuation the next line may still qualify this instruction.
        if not normalized.endswith(('.', '!')) and rest.strip():
            if not re.match(r'[ \t]*\n\s*#{1,6}[ \t]+\S', rest):
                return None
        # Use source offsets, not normalized lengths, for provider block checks.
        stop += len(tail) - len(content) + len(first)
        content = rest.lstrip()
    # A wrapped, unfamiliar or duplicate footer is not an omitted footer.
    if (re.match(r'(?:only\s+proceed|proceed\s+only)\b', content, re.I)
            or 'without loading a skill' in ' '.join(content.partition('\n')[0].lower().split())):
        return None
    return begin, stop, HEADING + GUIDANCE + text[catalog:end + len(END)]


def select(request, cached, mode='codex_responses'):
    slot = locate(request, mode)
    if not slot:
        return None
    path, _, text = slot
    if text != cached:
        return None
    span = skills_span(text)
    if not span:
        return None
    begin, original_end, replacement = span
    after = text[original_end:]
    value = request
    for key in path:
        value = value[key]
    if isinstance(value, list):
        start = 0
        for index, part in enumerate(value):
            stop = start + len(part['text'])
            if start <= begin and original_end <= stop:
                edited = text[start:begin] + replacement + text[original_end:stop]
                return replace_at(request, (*path, index, 'text'), edited)
            start = stop
        return None
    return replace_at(request, path, text[:begin] + replacement + after)
