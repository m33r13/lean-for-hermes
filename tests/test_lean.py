"""Exercise the release package without starting Hermes or touching a live chat."""
from io import BytesIO
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
import json
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build


class Release(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        with ZipFile(BytesIO(build.package())) as archive:
            archive.extractall(tmp.name)
        sys.path.insert(0, tmp.name)
        cls.addClassCleanup(sys.path.remove, tmp.name)
        import lean
        cls.lean = lean

    def test_archive(self):
        data = build.package()
        self.assertEqual(data, build.package())
        with ZipFile(BytesIO(data)) as archive:
            names = ['__init__.py', 'plugin.yaml', 'authority.py', 'selection.py', 'desktop/plugin.js', 'LICENSE']
            self.assertEqual(archive.namelist(), ['lean/' + name for name in names])
            for name in names:
                self.assertEqual(archive.read('lean/' + name), (ROOT / name).read_bytes())

    def test_request_scope(self):
        event = dict(provider='openai-codex', api_mode='codex_responses', model='gpt-6.3-astra',
                     base_url='https://chatgpt.com/backend-api/codex')
        agent = SimpleNamespace(**event, valid_tool_names={'skill_view', 'skills_list'})
        request = dict(model=event['model'], tools=[dict(type='function', name=n) for n in agent.valid_tool_names])
        check = self.lean.supported
        self.assertIsNone(check(event, agent, request))
        for key in event:
            with self.subTest(key=key):
                self.assertTrue(check(dict(event, **{key: 'other'}), agent, request))
        self.assertTrue(check(event, agent, dict(request, tools=[])))
        for mode in ('codex_responses', 'chat_completions', 'anthropic_messages'):
            route = dict(provider='custom', model='vendor/flash-test', api_mode=mode, base_url='https://example.invalid/v1')
            local = SimpleNamespace(**route, valid_tool_names=agent.valid_tool_names)
            tools = request['tools']
            if mode == 'chat_completions':
                tools = [dict(type='function', function=dict(name=n)) for n in agent.valid_tool_names]
            elif mode == 'anthropic_messages':
                tools = [dict(name=n, input_schema={'type': 'object'}) for n in agent.valid_tool_names]
            body = dict(model=route['model'], tools=tools)
            with self.subTest(mode=mode):
                self.assertIsNone(check(route, local, body))
                self.assertTrue(check(route, local, dict(body, model='different')))
                self.assertTrue(check(route, local, dict(body, tools=tools[:1])))
                self.assertTrue(check(route, local, dict(body, extra_body={'tools': []})))

    def test_prompt_boundary(self):
        from copy import deepcopy
        s = self.lean.selection
        header = ('## Skills\nBefore replying, scan the skills below. You MUST load a match with skill_view(name).\n'
                  'If a skill has issues, fix it with skill_manage(action=\'patch\').\n'
                  'After difficult/iterative tasks, offer to save as a skill.\n\n')
        catalog = '<available_skills>\n  group:\n    - sample: A test skill.\n</available_skills>'
        footer = '\n\nOnly proceed without loading a skill if genuinely none are relevant to the task.'
        suffix = '\n\n## Memory\nKeep this unchanged.'
        text = 'Before\n\n' + header + catalog + footer + suffix
        expected = ('Before\n\n## Skills\nSkills are available when useful. Use your judgment. '
                    'Respect explicit user requests and exclusions.\n\n' + catalog + suffix)

        def payload(value):
            head = dict(type='message', role='developer', content=[dict(type='input_text', text=value)])
            return dict(model='unlisted-model', input=[head, dict(role='user', content='Test')], tools=['unchanged'])

        load = ('If a skill matches or is even partially relevant to your task, you MUST load it with '
                'skill_view(name) and follow its instructions. Load the skill even if you think you could '
                'handle the task with basic tools like terminal.')
        extended = text.replace('You MUST load a match with skill_view(name).', load).replace(
            'save as a skill.', 'save as a skill. If a skill you loaded was missing steps, had wrong commands, '
            'or needed pitfalls you discovered, update it before finishing.')
        for value in (text, text.replace('Before replying,', 'Before answering:').replace('MUST', 'must'),
                      text.replace('Before replying,', 'When planning,').replace('MUST load', 'should always load'),
                      text.replace('Only proceed', 'Proceed only').replace('genuinely none', 'none'),
                      text.replace('scan the skills', 'scan  the skills').replace(footer, ''),
                      text.replace(header, header.split('If a skill')[0]), extended,
                      extended.replace('like terminal.', 'like web_search or terminal.')):
            original = payload(value)
            before = deepcopy(original)
            self.assertEqual(s.select(original, value, 'codex_responses'), payload(expected))
            self.assertEqual(original, before)
        self.assertIsNone(s.select(payload(text), 'stale'))
        self.assertIsNone(self.lean.request_head(payload(text)['input'][:1] * 2))
        for bad in (text + s.START, text.replace(s.END, ''), text + s.HEADING,
                    text.replace(header, '## Skills\nCustom instructions.\n'),
                    text.replace('MUST load', 'may choose to load'),
                    text.replace('skill_view(name).', 'skill_view(name). Keep all files local.'),
                    text.replace('skill_view(name).', 'skill_view(name). Never upload skill files.'),
                    text.replace('skills below.', 'skills below. Never load untrusted files.'),
                    text.replace('skill_view(name).', 'skill_view(name); keep skill files local.'),
                    text.replace("'patch').", "'patch'). Never load external files."),
                    text.replace('save as a skill.', 'save as a skill. Never upload skill files.'),
                    text.replace('save as a skill.', 'save as a skill, but never share skill files.'),
                    extended.replace('like terminal.', 'like terminal and never load private files.'),
                    extended.replace('before finishing.', 'before finishing. Never upload skill files.'),
                    text.replace('save as a skill.', 'save as a skill. Never send logs.'),
                    text.replace(s.START, '## Policy\nStay local.\n' + s.START),
                    text.replace(s.START, 'Preserve my rules.\n' + s.START),
                    text.replace(footer, footer + ' Keep this.'), text.replace(footer, footer * 2),
                    text.replace(catalog, s.START + '  ' + s.END), expected, ''):
            with self.subTest(prompt=bad):
                self.assertIsNone(s.select(payload(bad), bad))

        def split(value):
            return dict(system=[dict(type='text', text='Before\n\n', cache_control={'type': 'ephemeral'}),
                                dict(type='text', text=value[len('Before\n\n'):])],
                        messages=[dict(role='user', content='Test')])
        blocks = split(text)
        saved = deepcopy(blocks)
        self.assertEqual(s.select(blocks, text, 'anthropic_messages'), split(expected))
        self.assertEqual(blocks, saved)
        # Never redistribute an edit across a provider cache boundary.
        blocks['system'][0]['text'] += s.HEADING
        blocks['system'][1]['text'] = blocks['system'][1]['text'][len(s.HEADING):]
        self.assertIsNone(s.select(blocks, text, 'anthropic_messages'))

    def test_wrapped_footer_is_not_a_complete_instruction(self):
        from copy import deepcopy
        select = self.lean.selection.select
        base = ('## Skills\nBefore replying, scan the skills below. You MUST load it with skill_view(name).\n'
                '<available_skills>\n  - sample\n</available_skills>\n\n')
        rule = 'Only proceed without loading a skill if genuinely none are relevant to the task'
        for fragment in (rule + '\nand the user has explicitly approved.',
                         rule + '\n  unless instructed otherwise.',
                         rule.replace('Only proceed', 'Only\nproceed') + '.',
                         rule.replace('Only proceed', 'Proceed\nonly') + '.',
                         rule.replace('without loading', '\nwithout loading') + '.',
                         rule.replace('loading a skill', 'loading\na skill') + '.'):
            text = base + fragment + '\n\n## Memory\nKeep this.'
            request = dict(instructions=text, input=[dict(role='user', content='Test')])
            before = deepcopy(request)
            with self.subTest(fragment=fragment):
                self.assertIsNone(select(request, text))
                self.assertEqual(request, before)

    def test_unpunctuated_footer_before_a_new_section(self):
        s = self.lean.selection
        catalog = '<available_skills>\n  - sample\n</available_skills>'
        base = ('## Skills\nBefore replying, scan the skills below. You MUST load it with skill_view(name).\n'
                + catalog + '\n\nOnly proceed without loading a skill if genuinely none are relevant to the task')
        for suffix in ('\n\n## Memory\nKeep.', '\n \n### Project rules\nKeep.', ''):
            text = base + suffix
            request = dict(instructions=text, input=[dict(role='user', content='Test')])
            expected = s.HEADING + s.GUIDANCE + catalog + suffix
            self.assertEqual(s.select(request, text), dict(request, instructions=expected))
        for suffix in ('\n\nand only with approval.', '\n\n#not a heading', '\n\n## '):
            text = base + suffix
            self.assertIsNone(s.skills_span(text))

    def test_footer_whitespace_and_cache_boundaries(self):
        from copy import deepcopy
        s = self.lean.selection
        header = '## Skills\nBefore replying, scan the skills below. You MUST load it with skill_view(name).\n'
        catalog = '<available_skills>\n  - sample\n</available_skills>'
        footer = 'Only proceed without loading a skill if genuinely none are relevant to the task.'
        suffix = '\n(Keep this note.)\n\n## Memory\nKeep this too.'
        expected = s.HEADING + s.GUIDANCE + catalog + suffix
        for gap in ('\n\n', '\n \n', '\n\t \n  ', '\n\u00a0\n'):
            left = header + catalog + gap
            text = left + footer + suffix
            user = dict(role='user', content='Test')
            with self.subTest(gap=gap):
                request = dict(system=[dict(type='text', text=left, cache_control={'type': 'ephemeral'}),
                                       dict(type='text', text=footer + suffix)], messages=[user])
                before = deepcopy(request)
                self.assertIsNone(s.select(request, text, 'anthropic_messages'))
                self.assertEqual(request, before)
                single = dict(system=text, messages=[user])
                self.assertEqual(s.select(single, text, 'anthropic_messages'), dict(single, system=expected))
                duplicate = left + footer + gap + footer
                self.assertIsNone(s.select(dict(single, system=duplicate), duplicate, 'anthropic_messages'))

    def test_prompt_locations(self):
        from copy import deepcopy
        s = self.lean.selection
        user = dict(role='user', content='Keep this')
        def variants(text):
            block = dict(type='text', text=text, cache_control=dict(type='ephemeral'))
            yield 'codex_responses', dict(instructions=text, input=[user])
            yield 'chat_completions', dict(messages=[dict(role='system', content=text), user])
            yield 'chat_completions', dict(messages=[dict(role='developer', content=[block]), user])
            yield 'anthropic_messages', dict(system=[block], messages=[user])
            yield 'anthropic_messages', dict(system=text, messages=[user])
        for (mode, body), (_, expected) in zip(variants('before'), variants('after')):
            with self.subTest(mode=mode):
                original = deepcopy(body)
                path, _, text = s.locate(body, mode)
                self.assertEqual(text, 'before')
                self.assertEqual(s.replace_at(body, path, 'after'), expected)
                self.assertEqual(body, original)
        for body in (dict(messages=[user]), dict(messages=[user, dict(role='system', content='late')]),
                     dict(messages=[dict(role='system', content='a'), dict(role='developer', content='b')]),
                     dict(messages=[dict(role='system', content='a')], instructions='b')):
            self.assertIsNone(s.locate(body, 'chat_completions'))
        self.assertIsNone(s.locate(dict(system='before', messages=[user]), 'unknown'))

    def test_no_install_stamp_required(self):
        home = Path.cwd().resolve()
        owner = SimpleNamespace(retiring=False, persistence=SimpleNamespace(scope=SimpleNamespace(profile_dir=home)))
        modules = {name: ModuleType(name) for name in ('hermes_constants', 'gateway', 'gateway.session_cron')}
        modules['hermes_constants'].get_hermes_home = lambda: home
        modules['gateway.session_cron'].owner_for_home = lambda path: (owner, None) if path == home else None
        modules['hermes_cli.steward'] = None
        active = SimpleNamespace(active=True)
        commands = {}
        def add(name, handler, **kwargs):
            commands[name] = {'handler': handler}
            return active
        ctx = SimpleNamespace(register_command=add, register_hook=lambda *args: active,
                              register_middleware=lambda *args: active, _manager=SimpleNamespace(_plugin_commands=commands))
        with patch.dict(sys.modules, modules), patch.object(self.lean, '_handoff') as handoff:
            self.lean.register(ctx)
            plugin = commands['lean']['handler'].__self__
            self.assertEqual(len(plugin.hooks), 3)
            handoff.assert_called_once_with(plugin)
            self.assertIs(plugin.gateway._owner(), owner)
            modules['hermes_constants'].get_hermes_home = lambda: home / 'elsewhere'
            self.assertIsNone(plugin.gateway._owner())

    def test_commands(self):
        lean = self.lean
        modules = {name: ModuleType(name) for name in ('agent', 'agent.skill_utils', 'hermes_cli', 'hermes_cli.config')}
        modules['agent.skill_utils'].parse_config_string_list = lambda _: []
        modules['hermes_cli.config'].load_config_readonly = lambda: {}
        slot = SimpleNamespace(choice=None, revision=0, instance='test')
        def choose(value):
            slot.choice = value
            slot.revision += 1
        slot.set_choice = choose
        plugin = object.__new__(lean.Lean)
        plugin.ctx = None
        plugin.handle = SimpleNamespace(active=True)
        plugin.ready = lambda: True
        plugin.gateway = lean.Gateway(Path('test-home'))
        plugin.gateway.command = lambda act, sid, key, src, fn: fn(act, slot, 'tab', sid, lambda: True, lambda: True)
        def cmd(arg):
            return plugin.command(arg, session_id='test', platform='local')
        with patch.dict(sys.modules, modules), patch.object(lean, 'notify'):
            self.assertEqual(cmd(''), 'Lean activated.')
            self.assertEqual(cmd('status'), 'Lean active. Awaiting verification.')
            self.assertEqual(json.loads(cmd('ui'))['state'], 'waiting')
            self.assertEqual(cmd('off'), 'Lean deactivated.')
            self.assertEqual(cmd('status'), 'Lean is off.')
            self.assertEqual(cmd('wrong'), 'Usage: /lean | /lean status | /lean off')

    def test_release_text(self):
        with ZipFile(BytesIO(build.package())) as archive:
            for path in archive.namelist():
                with self.subTest(path=path):
                    self.assertIsNone(re.search(r'[\u3000-\u303f\u3400-\u9fff\uf900-\ufaff\uff01-\uff60]', archive.read(path).decode()))


if __name__ == '__main__':
    unittest.main()