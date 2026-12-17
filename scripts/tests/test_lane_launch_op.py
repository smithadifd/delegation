"""Launch/v1 parity and hostile responses, against a locally pinned engine."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_lane_engine_identity import (CLI, EngineRepo, facade,
                                       isolated_environment, real_engine as pinned_engine, scratch_guard)

FORMS = ('lane-build', 'lane-review', 'lane-blind', 'queued-build', 'delta-check', 'native-build')
WRAPPED = FORMS[:4]
HOOKED = FORMS[1:5]
ROOT = Path(__file__).resolve().parents[2]
READER = ROOT / 'scripts/lib/lane-launch-op.sh'


@pytest.fixture(autouse=True)
def cap_environment(monkeypatch):
    monkeypatch.delenv('XAI_CAP', raising=False)
    monkeypatch.delenv('ROLL_POOL_CAP', raising=False)


@pytest.fixture
def real_engine(pinned_engine):
    pinned_engine.manifest['entries']['G'] = scratch_guard(Path.home())
    pinned_engine.pin()
    return pinned_engine


def request(form='lane-review'):
    config = form in WRAPPED
    return dict(form=form, model='openai-codex/gpt-6.1-sol', thinking='high', cwd='/work/tree',
                wrapper_cwd='/handback' if config else None,
                roots=[['/git/common', 'write']] if form != 'delta-check' else [],
                config_path='/handback/config.yml' if config else None,
                background_threshold_ms=60000 if config else None,
                hook_path=os.path.expanduser(DEFAULT_HOOK) if form in HOOKED else None,
                output_schema='/schema.json' if form == 'native-build' else None,
                result_path='/result.json' if form == 'native-build' else None)


def captured(r):
    """Token snapshots of the four unchanged callers, read at the build base."""
    form, model, thinking = r['form'], r['model'], r['thinking']
    wrapper = []
    if form in WRAPPED:
        profile = '{ ' + ', '.join(json.dumps(p) + '=\"' + m + '\"' for p, m in r['roots']) + ' }'
        wrapper = ['codex', 'sandbox', '-C', r['wrapper_cwd'], '--permission-profile', 'lane',
                   '-c', 'permissions.lane.extends=\":workspace\"',
                   '-c', 'permissions.lane.filesystem=' + profile,
                   '-c', 'permissions.lane.network={ enabled=true }', '--']
    if form == 'native-build':
        agent = ['codex', 'exec', '-C', r['cwd'], '-s', 'workspace-write', '--add-dir', r['roots'][0][0],
                 '--json', '--output-schema', r['output_schema'], '-o', r['result_path'],
                 '--strict-config', '-m', model.split('/', 1)[1], '-c', 'model_reasoning_effort=' + thinking,
                 '-c', 'sandbox_workspace_write.network_access=false']
    elif form == 'delta-check':
        agent = ['omp', '-p', '--model', model, '--hook', r['hook_path'], '--thinking=' + thinking,
                 '--no-tools', '--no-session', '--mode', 'json']
    else:
        agent = ['omp', '-p', '--model', model, '--thinking', thinking, '--no-session']
        if form == 'queued-build':
            agent += ['--cwd', r['cwd'], '--mode', 'json', '--config', r['config_path'], '--hook', r['hook_path'],
                      '--tools=bash,edit,glob,grep,read,write']
        else:
            agent += ['--mode', 'json', '--cwd', r['cwd'], '--config', r['config_path']]
            if form != 'lane-build':
                agent += ['--no-rules']
            agent += ['--no-tools' if form == 'lane-blind' else '--tools=bash,edit,glob,grep,read,write']
            if form != 'lane-build':
                agent += ['--hook', r['hook_path']]
    label = None
    if form.startswith('lane-'):
        label = 'kind=' + form[5:] + '(omp -p --thinking ' + thinking + ')'
    elif form == 'queued-build':
        label = 'kind=build(omp -p --thinking ' + thinking + ' --mode json)'
    elif form == 'delta-check':
        label = 'kind=review(omp -p --no-tools --mode json)'
    pool = 'xai' if form == 'delta-check' else ('openai-codex' if form == 'queued-build' else None)
    cap = '6' if form == 'delta-check' else ('4' if form == 'queued-build' else None)
    return dict(wrapper=wrapper, agent=agent,
                config_text=('bash:\n  autoBackground:\n    enabled: false\n    thresholdMs: '
                             + str(r['background_threshold_ms']) + '\nasync:\n  enabled: false\n') if form in WRAPPED else None,
                hook_path=r['hook_path'], model=model, requires=['codex'] if wrapper else [], thinking=thinking,
                pool=pool, pool_cap=cap, label=label, harness='omp' if form == 'queued-build' else None,
                retry_match='is not supported when using Codex with a ChatGPT account' if form == 'native-build' else None)


@pytest.mark.parametrize('form', ['lane-review', 'lane-blind', 'delta-check'])
@pytest.mark.parametrize('change', ['missing', 'drift'])
def test_guard_rechecked_before_adapter(facade, real_engine, form, change, monkeypatch):
    r = request(form)
    assert facade.engine_call('A', 'launch', r) == captured(r)
    module = Path(r['hook_path'])
    if change == 'missing':
        module.unlink()
    else:
        module.write_bytes(b'changed')
    monkeypatch.setattr(facade, '_implementation', lambda *_: pytest.fail('adapter ran before guard'))
    with pytest.raises(facade.Refusal, match='lane_engine_guard_unverified'):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('source', ['caller', 'default'])
def test_wrong_guard(facade, real_engine, source):
    r = request()
    other = Path.home() / 'other.mjs'
    other.write_bytes(Path(r['hook_path']).read_bytes())
    r['hook_path'] = str(other) if source == 'caller' else None
    real_engine.source += f'\nQUEUED_BUILD_HOOK = {str(other)!r}\n'
    real_engine.pin()
    with pytest.raises(facade.Refusal, match='lane_engine_guard_unverified'):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('form', ['lane-build', 'queued-build', 'native-build'])
def test_build_without_guard(facade, pinned_engine, form):
    r = request(form)
    assert facade.engine_call('A', 'launch', r) == captured(r)


@pytest.mark.parametrize('form', FORMS)
def test_parity(facade, real_engine, form, monkeypatch):
    monkeypatch.delenv('XAI_CAP', raising=False)
    r = request(form)
    actual = facade.engine_call('A', 'launch', r)
    assert actual == captured(r), 'whole response must equal the captured launcher shape'
    assert actual['wrapper'] + actual['agent'] + ['brief\nbody'] == captured(r)['wrapper'] + captured(r)['agent'] + ['brief\nbody']


@pytest.mark.parametrize('form', WRAPPED)
def test_path_bytes(facade, real_engine, form):
    r = request(form)
    path = '/path with spaces/\"quoted\"\nnext'
    r.update(cwd=path, wrapper_cwd=path, config_path=path, roots=[[path, 'write'], ['/read', 'read']])
    assert facade.engine_call('A', 'launch', r) == captured(r), 'path bytes must survive JSON and profile rendering'


@pytest.mark.parametrize('form', FORMS)
def test_unplugged(facade, form):
    with pytest.raises(facade.Refusal, match='lane_engine_unconfigured'):
        facade.engine_call('A', 'launch', request(form))


@pytest.mark.parametrize('form', FORMS)
def test_verification(facade, real_engine, form):
    (real_engine.path / 'engine.py').write_text(real_engine.source + '\n# drift\n')
    with pytest.raises(facade.Refusal, match='lane_engine_adapter_unverified'):
        facade.engine_call('A', 'launch', request(form))


def hostile(facade, real_engine, r, response):
    real_engine.source = 'def call(*args):\n    return ' + repr(response) + '\n'
    real_engine.pin()
    with pytest.raises(facade.Refusal, match='lane_engine_response_invalid'):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('change', ['extra', 'repeat', 'bare', 'drop', 'model'])
def test_agent_grammar(facade, real_engine, form, change):
    r = request(form)
    response = captured(r)
    agent = response['agent']
    if change == 'extra':
        agent += ['--unknown']
    elif change == 'repeat':
        agent += agent[2:4]
    elif change == 'bare':
        agent.insert(2, '--')
    elif change == 'drop':
        agent.pop()
    else:
        flag = '-m' if form == 'native-build' else '--model'
        agent[agent.index(flag) + 1] = 'another/model'
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form', WRAPPED)
@pytest.mark.parametrize('change', ['extra', 'repeat', 'bare', 'root'])
def test_wrapper_grammar(facade, real_engine, form, change):
    r = request(form)
    response = captured(r)
    wrapper = response['wrapper']
    if change == 'extra':
        wrapper.insert(-1, '--unknown')
    elif change == 'repeat':
        wrapper[-1:-1] = wrapper[2:4]
    elif change == 'bare':
        wrapper.insert(2, '--')
    else:
        wrapper[wrapper.index('-c', 8) + 1] = 'permissions.lane.filesystem={ "/"="write" }'
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form', HOOKED)
@pytest.mark.parametrize('change', ['drop', 'replace-both'])
def test_caller_hook(facade, real_engine, form, change):
    r = request(form)
    response = captured(r)
    i = response['agent'].index('--hook')
    if change == 'drop':
        del response['agent'][i:i+2]
    else:
        response['agent'][i+1] = response['hook_path'] = '/other/guard'
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form,change', [
    ('lane-review', "request['form'] = 'queued-build'"),
    ('lane-review', "request['model'] = 'openai-codex/other-model'"),
    ('lane-review', "request['thinking'] = 'low'"),
    ('lane-review', "request['cwd'] = '/other/worktree'"),
    ('lane-review', "request['wrapper_cwd'] = '/other/handback'"),
    ('lane-review', "request['config_path'] = '/other/config.yml'"),
    ('lane-review', "request['background_threshold_ms'] = 1"),
    ('lane-review', "request['roots'].append(['/other/root', 'write'])"),
    ('lane-review', "request['roots'][0] = ['/other/root', 'write']"),
    ('lane-review', "request['roots'][0][0] = '/other/root'"),
    ('lane-review', "request['roots'][0][1] = 'read'"),
    ('native-build', "request['roots'][0][0] = '/other/git'"),
    ('native-build', "request['output_schema'] = '/other/schema.json'"),
    ('native-build', "request['result_path'] = '/other/result.json'"),
    *[(form, "request['hook_path'] = '/other/guard.mjs'") for form in HOOKED],
])
def test_adapter_cannot_rebind_request(facade, real_engine, form, change):
    real_engine.source += (
        '\n_original_call = call\n'
        'def call(entry, operation, request):\n'
        '    if (entry, operation) == ("A", "launch"):\n'
        f'        {change}\n'
        '    return _original_call(entry, operation, request)\n'
    )
    real_engine.pin()
    caller_request = request(form)
    original = json.loads(json.dumps(caller_request))
    with pytest.raises(facade.Refusal, match='lane_engine_response_invalid'):
        facade.engine_call('A', 'launch', caller_request)
    assert caller_request == original, 'adapter must not mutate caller-owned request data'


@pytest.mark.parametrize('form', ['lane-blind', 'delta-check'])
def test_no_tools(facade, real_engine, form):
    r = request(form)
    response = captured(r)
    response['agent'].remove('--no-tools')
    hostile(facade, real_engine, r, response)


def test_native_sandbox(facade, real_engine):
    r = request('native-build')
    response = captured(r)
    response['agent'][5] = 'danger-full-access'
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('field', ['thinking', 'requires', 'label', 'retry_match', 'harness', 'config_text', 'hook_path', 'model'])
def test_response_fields(facade, real_engine, form, field):
    r = request(form)
    response = captured(r)
    if field == 'requires':
        response[field] = response[field] + ['extra']
    elif field == 'retry_match' and form == 'native-build':
        response[field] = ''
    else:
        response[field] = 'changed\t\n' if field == 'label' else 'changed'
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('change', ['form', 'extra', 'missing', 'type', 'nul', 'thinking'])
def test_request_grammar(facade, form, change):
    r = request(form)
    if change == 'form':
        r['form'] = 'Lane-build'
    elif change == 'extra':
        r['extra'] = 0
    elif change == 'missing':
        del r['cwd']
    elif change == 'type':
        r['roots'] = '/root'
    elif change == 'nul':
        r['cwd'] = '/root\0'
    else:
        r['thinking'] = ''
    with pytest.raises(facade.Refusal, match='lane_engine_request_invalid'):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('model,token', [('google-antigravity/gemini-3-pro', 'gemini_pro_refused'),
                                         ('opencode-go/model', 'pool_config_retired_pool')])
def test_model_policy(facade, real_engine, model, token):
    r = request()
    r['model'] = model
    with pytest.raises(facade.Refusal, match=token):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('model', ['xai-oauth/grok-4.7', 'gpt-6.1-sol', 'openai/model'])
def test_native_provider(facade, real_engine, model):
    r = request('native-build')
    r['model'] = model
    with pytest.raises(facade.Refusal, match='lane_engine_request_invalid'):
        facade._validate('A', 'launch', r, 0)
    with pytest.raises(facade.Refusal, match='lane_engine_request_invalid'):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('form', ['queued-build', 'delta-check'])
@pytest.mark.parametrize('cap', ['2', 'bad', '0'])
def test_cap(facade, real_engine, monkeypatch, form, cap):
    monkeypatch.setenv('XAI_CAP', cap)
    monkeypatch.setenv('ROLL_POOL_CAP', '99')
    r = request(form)
    r['model'] = 'xai-oauth/grok-4.7'
    actual = facade.engine_call('A', 'launch', r)
    assert actual['pool'] == 'xai'
    assert actual['pool_cap'] == cap, 'only XAI_CAP belongs to the adapter; ROLL_POOL_CAP belongs to roll-queue'


def wire(response):
    records = ['launch/v1']
    for field in ('wrapper', 'agent', 'config_text', 'hook_path', 'model', 'requires', 'thinking', 'pool', 'pool_cap', 'label', 'harness', 'retry_match'):
        value = response[field]
        records.extend([str(len(value)), *value] if isinstance(value, list) else [value or ''])
    return ('\0'.join(records + ['end']) + '\0').encode()


def reader(payload, shell='bash'):
    # stdin is the real injection boundary; no production test switch or temp file.
    script = 'set -eu\nsource "$1"\nlane_launch_read || exit $?\nprintf "%s\\0" ${LANE_LAUNCH_WRAPPER[@]+"${LANE_LAUNCH_WRAPPER[@]}"} "${LANE_LAUNCH_AGENT[@]}" "$LANE_LAUNCH_CONFIG_TEXT"\n'
    return subprocess.run([shell, '-c', script, 'reader', str(READER)], input=payload, capture_output=True, timeout=5)


@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('shell', ['bash', '/bin/bash'])
def test_reader(form, shell):
    response = captured(request(form))
    result = reader(wire(response), shell)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ('\0'.join(response['wrapper'] + response['agent'] + [response['config_text'] or '']) + '\0').encode()


@pytest.mark.parametrize('change', ['header', 'count', 'negative', 'overflow', 'noncanonical', 'plus', 'end', 'unterminated', 'extra', 'tail'])
def test_truncated_transport(change):
    payload = wire(captured(request()))
    if change == 'header':
        payload = payload.replace(b'launch/v1', b'launch/v2')
    elif change == 'count':
        payload = payload.replace(b'launch/v1\0', b'launch/v1\0bad', 1)
    elif change == 'negative':
        payload = payload.replace(b'launch/v1\0', b'launch/v1\0-', 1)
    elif change == 'overflow':
        payload = payload.replace(b'launch/v1\0', b'launch/v1\0' + b'99999999999999999999999', 1)
    elif change == 'noncanonical':
        payload = payload.replace(b'launch/v1\0', b'launch/v1\0' + b'0', 1)
    elif change == 'plus':
        payload = payload.replace(b'launch/v1\0', b'launch/v1\0+', 1)
    elif change == 'end':
        payload = payload[:-4]
    elif change == 'unterminated':
        payload = payload[:-1]
    elif change == 'tail':
        payload += b'extra'
    else:
        payload += b'extra\0'
    result = reader(payload)
    assert result.returncode != 0, 'malformed transport must not publish launch arrays'
    assert b'lane_engine_response_invalid' in result.stderr
    assert result.stdout == b''


@pytest.mark.parametrize('form', FORMS)
def test_cli_wire(real_engine, form):
    r = request(form)
    result = subprocess.run([sys.executable, '-I', str(CLI), 'engine', 'A', 'launch',
                             '--request-json', json.dumps(r), '--nul'], capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout == wire(captured(r)), 'NUL transport must preserve every field and end marker'


@pytest.mark.parametrize('field,value', [('agent', None), ('agent', ['omp', '-p', '\0']), ('wrapper', [7]),
                                       ('requires', None), ('thinking', 7), ('extra', 'x')])
def test_response_shape(facade, real_engine, field, value):
    r = request()
    response = captured(r)
    response[field] = value
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('response_key', [False, True])
def test_launch_classes(facade, monkeypatch, response_key):
    fields = dict(facade.FIELD_CLASSES)
    sides = list(fields[('A', 'launch')])
    sides[int(response_key)] = {**sides[int(response_key)], 'undeclared': 'text'}
    fields[('A', 'launch')] = tuple(sides)
    monkeypatch.setattr(facade, 'FIELD_CLASSES', fields)
    with pytest.raises(facade.Refusal, match='lane_engine_contract_invalid'):
        facade._validate('A', 'launch', captured(request()) if response_key else request(), int(response_key))


@pytest.mark.parametrize('form', FORMS)
def test_reader_all_fields(form):
    response = captured(request(form))
    script = ('set -eu\nsource "$1"\nlane_launch_read || exit $?\n'
              'printf "%s\\0" ${LANE_LAUNCH_REQUIRES[@]+"${LANE_LAUNCH_REQUIRES[@]}"} "$LANE_LAUNCH_HOOK_PATH" '
              '"$LANE_LAUNCH_MODEL" "$LANE_LAUNCH_THINKING" "$LANE_LAUNCH_POOL" "$LANE_LAUNCH_POOL_CAP" '
              '"$LANE_LAUNCH_LABEL" "$LANE_LAUNCH_HARNESS" "$LANE_LAUNCH_RETRY_MATCH"\n')
    result = subprocess.run(['bash', '-c', script, 'reader', str(READER)],
                            input=wire(response), capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr
    expected = response['requires'] + [response[name] or '' for name in
                ('hook_path', 'model', 'thinking', 'pool', 'pool_cap', 'label', 'harness', 'retry_match')]
    assert result.stdout == ('\0'.join(expected) + '\0').encode()


def test_shell_operation_unplugged(tmp_path):
    script = 'source "$1"\nlane_launch_op "$2" "$3"\n'
    result = subprocess.run(['bash', '-c', script, 'reader', str(READER), str(CLI), json.dumps(request())],
                            capture_output=True, timeout=10)
    assert result.returncode != 0 and result.stdout == b''
    assert b'lane_engine_unconfigured' in result.stderr


def test_shell_operation(real_engine):
    script = 'source "$1"\nlane_launch_op "$2" "$3" || exit $?\nprintf "%s\\0" "${LANE_LAUNCH_AGENT[@]}"\n'
    r = request()
    result = subprocess.run(['bash', '-c', script, 'reader', str(READER), str(CLI), json.dumps(r)],
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ('\0'.join(captured(r)['agent']) + '\0').encode()


@pytest.mark.parametrize('position', [0, 1])
@pytest.mark.parametrize('form,command', [*[(form, 'agent') for form in FORMS],
                                          *[(form, 'wrapper') for form in WRAPPED]])
def test_command_prefix(facade, real_engine, form, command, position):
    r = request(form)
    response = captured(r)
    response[command][position] = 'other'
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form', WRAPPED)
def test_wrapper_terminator(facade, real_engine, form):
    r = request(form)
    response = captured(r)
    response['wrapper'][-1] = '--other'
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('field,value', [('pool', 'xai'), ('pool_cap', '6')])
@pytest.mark.parametrize('form', ['lane-build', 'lane-review', 'lane-blind', 'native-build'])
def test_pool_absent(facade, real_engine, form, field, value):
    r = request(form)
    response = captured(r)
    response[field] = value
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form', ['delta-check', 'native-build'])
def test_wrapper_absent(facade, real_engine, form):
    r = request(form)
    response = captured(r)
    # A real wrapper with the requires that matches it: only the empty-wrapper rule objects.
    response.update(wrapper=captured(request())['wrapper'], requires=['codex'])
    hostile(facade, real_engine, r, response)


@pytest.mark.parametrize('form', WRAPPED)
def test_wrapper_present(facade, real_engine, form):
    r = request(form)
    response = captured(r)
    response.update(wrapper=[], requires=[])
    hostile(facade, real_engine, r, response)


# These values pass the response type grammar, so only the form's own check can refuse them.
@pytest.mark.parametrize('value', [pytest.param(None, id='absent'), pytest.param('', id='empty'),
                                   pytest.param('two pools', id='space')])
@pytest.mark.parametrize('form', ['queued-build', 'delta-check'])
def test_pool_token(facade, real_engine, form, value):
    r = request(form)
    response = captured(r)
    response['pool'] = value
    hostile(facade, real_engine, r, response)


# The cap's value stays open (test_cap); only its absence is for this check to refuse.
@pytest.mark.parametrize('form', ['queued-build', 'delta-check'])
def test_pool_cap_text(facade, real_engine, form):
    r = request(form)
    response = captured(r)
    response['pool_cap'] = None
    hostile(facade, real_engine, r, response)


NO_FORM_FIELDS = dict(wrapper_cwd=None, config_path=None, background_threshold_ms=None,
                      hook_path=None, output_schema=None, result_path=None)


# Each case changes one condition of an otherwise admitted request. With no engine
# configured, a request the grammar lets through refuses by a different name.
@pytest.mark.parametrize('form,changes', [
    pytest.param('lane-review', {'form': ['lane-review']}, id='form-type'),
    pytest.param('lane-review', {'form': 'unknown', **NO_FORM_FIELDS}, id='form-known'),
    pytest.param('lane-review', {'model': 'openai-codex/a model'}, id='model-token'),
    pytest.param('lane-review', {'cwd': 'work/tree'}, id='path-absolute'),
    pytest.param('lane-review', {'roots': {}}, id='roots-list'),
    pytest.param('lane-review', {'roots': [('/git/common', 'write')]}, id='root-list'),
    pytest.param('lane-review', {'roots': [['/git/common', 'write', 'extra']]}, id='root-pair'),
    pytest.param('lane-review', {'roots': [['git/common', 'write']]}, id='root-path'),
    pytest.param('lane-review', {'roots': [['/git/common', 'execute']]}, id='root-mode'),
    pytest.param('lane-review', {'wrapper_cwd': 'handback'}, id='wrapped-wrapper-cwd'),
    pytest.param('lane-review', {'config_path': 'config.yml'}, id='wrapped-config-path'),
    pytest.param('lane-review', {'background_threshold_ms': True}, id='threshold-type'),
    pytest.param('lane-review', {'background_threshold_ms': 0}, id='threshold-positive'),
    pytest.param('delta-check', {'wrapper_cwd': '/handback'}, id='unwrapped-wrapper-cwd'),
    pytest.param('delta-check', {'config_path': '/handback/config.yml'}, id='unwrapped-config-path'),
    pytest.param('delta-check', {'background_threshold_ms': 60000}, id='unwrapped-threshold'),
    pytest.param('lane-review', {'hook_path': 'guard.mjs'}, id='hooked-path'),
    pytest.param('lane-build', {'hook_path': '/hooks/guard.mjs'}, id='unhooked-path'),
    pytest.param('native-build', {'output_schema': 'schema.json'}, id='native-output-schema'),
    pytest.param('native-build', {'result_path': 'result.json'}, id='native-result-path'),
    pytest.param('native-build', {'roots': [['/git/common', 'write'], ['/other', 'write']]}, id='native-one-root'),
    pytest.param('native-build', {'roots': [['/git/common', 'read']]}, id='native-write-root'),
    pytest.param('native-build', {'model': 'openai-codex/'}, id='native-model-id'),
    pytest.param('lane-review', {'output_schema': '/schema.json'}, id='other-output-schema'),
    pytest.param('lane-review', {'result_path': '/result.json'}, id='other-result-path'),
    pytest.param('delta-check', {'roots': [['/git/common', 'write']]}, id='delta-no-roots'),
])
def test_request_condition(facade, form, changes):
    r = {**request(form), **changes}
    with pytest.raises(facade.Refusal, match='lane_engine_request_invalid'):
        facade.engine_call('A', 'launch', r)


DEFAULT_MODEL = 'xai-oauth/grok-4.7'
DEFAULT_HOOK = '~' + '/.claude/hooks/destructive-command-guard.omp-hook.mjs'


@pytest.mark.parametrize('form,asked', [
    *[('delta-check', asked) for asked in [('hook_path',), ('model',), ('thinking',),
                                          ('model', 'hook_path', 'thinking')]],
    ('lane-review', ('hook_path',)), ('lane-blind', ('hook_path',)),
])
def test_review_defaults(facade, real_engine, form, asked):
    r = request(form)
    filled = dict(r)
    for field in asked:
        r[field] = None
    if 'model' in asked:
        filled['model'] = DEFAULT_MODEL
    if 'hook_path' in asked:
        filled['hook_path'] = os.path.expanduser(DEFAULT_HOOK)
    if 'thinking' in asked:
        filled['thinking'] = 'medium' if 'grok' in filled['model'].lower() else 'high'
    assert facade.engine_call('A', 'launch', r) == captured(filled), 'caller overrides bind independently'


@pytest.mark.parametrize('form,field,value', [
    (form, field, value)
    for form, field in [('delta-check', 'model'), ('delta-check', 'thinking'),
                        *[(form, 'hook_path') for form in ('delta-check', 'lane-review', 'lane-blind')]]
    for value in [None, '', 'two words', *(['relative.mjs'] if field == 'hook_path' else [])]
])
def test_review_default_refusals(facade, real_engine, form, field, value):
    r = request(form)
    response = captured(r)
    r[field] = None
    response[field] = value
    flag = {'model': '--model', 'hook_path': '--hook', 'thinking': '--thinking=high'}[field]
    if value not in (None, ''):
        if field == 'thinking':
            response['agent'][response['agent'].index(flag)] = '--thinking=' + value
        else:
            response['agent'][response['agent'].index(flag) + 1] = value
    real_engine.source = 'def call(*args):\n    return ' + repr(response) + '\n'
    real_engine.pin()
    token = ('lane_engine_default_' + {'hook_path': 'hook'}.get(field, field) + '_missing'
             if value in (None, '') else 'lane_engine_response_invalid')
    with pytest.raises(facade.Refusal) as caught:
        facade.engine_call('A', 'launch', r)
    assert caught.value.token == token, 'invalid default must refuse by name'


@pytest.mark.parametrize('omitted,changed', [
    ('model', 'hook_path'), ('model', 'thinking'),
    ('hook_path', 'model'), ('hook_path', 'thinking'),
    ('thinking', 'model'), ('thinking', 'hook_path'),
])
def test_omission_does_not_unbind_override(facade, real_engine, omitted, changed):
    r = request('delta-check')
    response = captured(r)
    r[omitted] = None
    value = {'model': 'other/model', 'hook_path': '/other/guard.mjs', 'thinking': 'low'}[changed]
    response[changed] = value
    if changed == 'thinking':
        response['agent'][response['agent'].index('--thinking=high')] = '--thinking=' + value
    else:
        flag = '--hook' if changed == 'hook_path' else '--model'
        response['agent'][response['agent'].index(flag) + 1] = value
    real_engine.source = 'def call(*args):\n    return ' + repr(response) + '\n'
    real_engine.pin()
    with pytest.raises(facade.Refusal, match='lane_engine_response_invalid'):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('asked', [('model',), ('hook_path',), ('model', 'hook_path')],
                         ids=['model', 'hook', 'both'])
def test_engine_default(facade, real_engine, asked):
    r = request('queued-build')
    filled = dict(r)
    for name in asked:
        r[name] = None
    if 'model' in asked:
        filled['model'] = DEFAULT_MODEL
    if 'hook_path' in asked:
        filled['hook_path'] = os.path.expanduser(DEFAULT_HOOK)
    expected = captured(filled)
    if 'model' in asked:
        expected.update(pool='xai', pool_cap='6')
    assert facade.engine_call('A', 'launch', r) == expected, 'each missing value takes the engine default on its own'


def refused_default(facade, real_engine, asked, response, token):
    r = request('queued-build')
    r[asked] = None
    real_engine.source = 'def call(*args):\n    return ' + repr(response) + '\n'
    real_engine.pin()
    with pytest.raises(facade.Refusal) as caught:
        facade.engine_call('A', 'launch', r)
    assert caught.value.token == token, caught.value


@pytest.mark.parametrize('value', [None, ''], ids=['absent', 'empty'])
@pytest.mark.parametrize('field,token', [('model', 'lane_engine_default_model_missing'),
                                         ('hook_path', 'lane_engine_default_hook_missing')])
def test_default_missing(facade, real_engine, field, token, value):
    response = captured(request('queued-build'))
    response[field] = value
    refused_default(facade, real_engine, field, response, token)


# The argv repeats the bad value, so only the default's own check can refuse it.
@pytest.mark.parametrize('field,flag,value', [('model', '--model', 'openai-codex/a model'),
                                              ('hook_path', '--hook', 'guard.mjs')])
def test_default_grammar(facade, real_engine, field, flag, value):
    response = captured(request('queued-build'))
    response[field] = response['agent'][response['agent'].index(flag) + 1] = value
    refused_default(facade, real_engine, field, response, 'lane_engine_response_invalid')


def test_default_model_policy(facade, real_engine):
    real_engine.source += '\nQUEUED_BUILD_MODEL = "google-antigravity/gemini-3-pro"\n'
    real_engine.pin()
    r = request('queued-build')
    r['model'] = None
    with pytest.raises(facade.Refusal, match='gemini_pro_refused'):
        facade.engine_call('A', 'launch', r)


@pytest.mark.parametrize('form,field', [
    *[(form, 'model') for form in FORMS if form not in ('queued-build', 'delta-check')],
    *[(form, 'thinking') for form in FORMS if form != 'delta-check'],
])
def test_only_intended_forms_ask(facade, form, field):
    r = request(form)
    r[field] = None
    with pytest.raises(facade.Refusal, match='lane_engine_request_invalid'):
        facade.engine_call('A', 'launch', r)


def test_unknown_operation(facade):
    with pytest.raises(facade.Refusal, match='lane_engine_request_invalid'):
        facade.engine_call('A', 'other', request())


def test_nul_requires_launch():
    result = subprocess.run([sys.executable, '-I', str(CLI), 'engine', 'M', 'surfaces',
                             '--request-json', '{}', '--nul'], capture_output=True, timeout=10)
    assert result.returncode == 2 and result.stdout == b''
    assert result.stderr.startswith(b'lane_engine: lane_engine_request_invalid: NUL transport requires A launch'), result.stderr
