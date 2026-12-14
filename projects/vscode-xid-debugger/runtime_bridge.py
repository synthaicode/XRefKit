"""Project-owned VS Code composition root for public Runtime 0.0.2 primitives.

No Codex launcher/origin emulation. A configured bounded public read tool uses an additive project transport.
"""
from contextlib import closing
import hashlib
from http.client import HTTPSConnection
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from uuid import UUID

from xrefkit_openai_runtime.desktop_admission import Request, WorkflowReference, api_enabled
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote
from xrefkit_openai_runtime.desktop_responses import ResponsesTransport


def object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_key')
        result[key] = value
    return result


def parse(text):
    return json.loads(text, object_pairs_hook=object_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid_number')))


def digest(value):
    return hashlib.sha256(value).hexdigest()


def pinned(config):
    for path_key, hash_key in [('runLog', 'runSha256'), ('bindingRequest', 'requestSha256')]:
        data = Path(config[path_key]).read_bytes()
        if len(data) > 1048576 or digest(data) != config[hash_key]:
            raise ValueError('runtime_binding_stale')


def binding(config):
    pinned(config)
    result = subprocess.run([config['corePython'], '-I', '-B', '-m', 'xrefkit', 'workflow',
                             'bind-execution', '--log', config['runLog'], '--request',
                             config['bindingRequest'], '--json'], capture_output=True, stdin=subprocess.DEVNULL, timeout=20, check=True)
    if len(result.stdout) > 1048576:
        raise ValueError('runtime_binding_invalid')
    value = parse(result.stdout)
    reference = WorkflowReference.read({'log': config['runLog'], 'scope': config['scope'], 'binding': value})
    # This binding was just rebuilt by Core above; do not rebuild twice or inherit the control pipe.
    if config['scope'] not in value['scope_in'] or config['scope'] in value['scope_out']:
        raise ValueError('runtime_scope_refused')
    pinned(config)
    return reference


def models(config):
    key = os.environ.get('OPENAI_API_KEY', '').strip()
    if not key:
        raise ValueError('runtime_credential_missing')
    headers = {'Authorization': 'Bearer ' + key}
    if config['project']:
        headers['OpenAI-Project'] = config['project']
    with closing(HTTPSConnection('api.openai.com', timeout=15)) as connection:
        connection.request('GET', '/v1/models', headers=headers)
        response = connection.getresponse()
        raw = response.read(1048577)
        if response.status != 200 or len(raw) > 1048576:
            raise ValueError('runtime_models_unavailable')
    data = parse(raw)
    inventory = {item['id'] for item in data['data'] if isinstance(item, dict) and isinstance(item.get('id'), str)}
    # Inventory access does not prove endpoint capability; only explicit host-priced candidates are exposed.
    return [model for model in config['prices'] if model in inventory]


def validate(config):
    fields = {'corePython', 'runLog', 'bindingRequest', 'runSha256', 'requestSha256', 'scope',
              'apiConfig', 'journal', 'project', 'prices', 'purpose', 'capMicrousd',
              'reservationMicrousd', 'maxOutputTokens', 'maxInputBytes', 'deadlineMs', 'allowStoredResponses'}
    session = config.get('sessionPayload')
    sequential = type(session) is dict and session.get('contextFlow') == 'skill_then_xid'
    if sequential and ({'workspaceTools', 'selectedWork', 'p20Trial'} & config.keys()):
        raise ValueError('runtime_session_invalid_payload')
    if 'readTool' in config:
        fields.add('readTool')
        if config['readTool'] is not True:
            raise ValueError('runtime_invalid_config')
    if 'contextSelection' in config:
        fields.add('contextSelection')
        selection = config['contextSelection']
        if not config.get('readTool') or config.get('scope') != 'project8-context-read' or 'continuation' in config or 'reviewReasoningEffort' in config:
            raise ValueError('runtime_invalid_context_selection')
        if not isinstance(selection, dict) or set(selection) != {'skills', 'documents', 'tool'}:
            raise ValueError('runtime_invalid_context_selection')
        tool = selection['tool']
        expected_name = 'get_skill' if sequential else 'select_xrefkit_context'
        if not isinstance(tool, dict) or tool.get('name') != expected_name:
            raise ValueError('runtime_invalid_context_selection')
        if sequential:
            skills = selection['skills']
            if (type(skills) is not list or not 1 <= len(skills) <= 200
                    or selection['documents'] != []
                    or any(type(row) is not dict or set(row) != {'id', 'hint', 'xid', 'sha256'}
                           or type(row['id']) is not str or not re.fullmatch(r'[a-z0-9_.-]{1,100}', row['id'])
                           or type(row['hint']) is not str
                           or type(row['xid']) is not str or not re.fullmatch(r'[A-F0-9]{12}', row['xid'])
                           or type(row['sha256']) is not str or not re.fullmatch(r'[a-f0-9]{64}', row['sha256'])
                           for row in skills)
                    or len({row['id'] for row in skills}) != len(skills)
                    or len({row['xid'] for row in skills}) != len(skills)):
                raise ValueError('runtime_invalid_context_selection')
            if (set(tool) != {'type', 'name', 'description', 'strict', 'parameters'}
                    or tool['type'] != 'function' or tool['strict'] is not True
                    or type(tool['description']) is not str
                    or tool['parameters'] != {
                        'type': 'object', 'properties': {'skill_id': {
                            'type': 'string', 'enum': [row['id'] for row in skills]}},
                        'required': ['skill_id'], 'additionalProperties': False,
                    }):
                raise ValueError('runtime_invalid_context_selection')
    if 'sessionPayload' in config:
        fields.add('sessionPayload')
        payload_keys = {'startup', 'previous'} | ({'contextFlow'} if sequential else set())
        if not config.get('contextSelection') or type(session) is not dict or set(session) != payload_keys:
            raise ValueError('runtime_session_invalid_payload')
        startup = session['startup']
        previous = session['previous']
        protocols = {'initial_protocol_selection', 'prompt_flow_protocol', 'workflow_protocol', 'reporting_protocol'}
        startup_keys = protocols | {'startup_contract_pack'} | ({'skill_catalog'} if sequential else set())
        if (type(startup) is not dict or set(startup) != startup_keys
                or not isinstance(startup['startup_contract_pack'], str)
                or not all(isinstance(startup[name], dict) for name in protocols)
                or len(json.dumps(startup, ensure_ascii=False).encode()) > 45000
                or (previous is not None and (type(previous) is not str or len(previous.encode()) > 18000))):
            raise ValueError('runtime_session_invalid_payload')
        if sequential:
            catalog = startup['skill_catalog']
            if (type(catalog) is not list or not 1 <= len(catalog) <= 200
                    or any(type(row) is not dict or set(row) != {'id', 'summary'}
                           or type(row['id']) is not str or not re.fullmatch(r'[a-z0-9_.-]{1,100}', row['id'])
                           or type(row['summary']) is not str or not row['summary'].strip()
                           or len(row['summary']) > 180
                           for row in catalog)):
                raise ValueError('runtime_session_invalid_payload')
            catalog_ids = {row['id'] for row in catalog}
            if len(catalog_ids) != len(catalog) or not {row['id'] for row in skills} <= catalog_ids:
                raise ValueError('runtime_session_invalid_payload')
    if 'workspaceTools' in config:
        fields.add('workspaceTools')
        if (not config.get('sessionPayload') or not isinstance(config['workspaceTools'], list)
                or len(config['workspaceTools']) != 3 or 'selectedWork' in config
                or 'workspaceOrigin' not in config):
            raise ValueError('runtime_workspace_tools_invalid')
    if 'workspaceOrigin' in config:
        fields.add('workspaceOrigin')
        origin = config['workspaceOrigin']
        if (not config.get('contextSelection') or type(origin) is not dict
                or set(origin) != {'root', 'target', 'beforeSha256', 'checkerSha256'}
                or any(type(value) is not str for value in origin.values())
                or any(not re.fullmatch(r'[a-f0-9]{64}', origin[key])
                       for key in ('beforeSha256', 'checkerSha256'))):
            raise ValueError('runtime_workspace_origin_invalid')
        try:
            root, target = (Path(origin[key]) for key in ('root', 'target'))
            if (not root.is_absolute() or not target.is_absolute()
                    or root.resolve(strict=True) != root or target.resolve(strict=True) != target
                    or not root.is_dir() or not target.is_file()
                    or not target.is_relative_to(root) or target.name != 'chat-view.js'):
                raise ValueError('runtime_workspace_origin_invalid')
        except OSError as error:
            raise ValueError('runtime_workspace_origin_invalid') from error
    if 'p20Trial' in config:
        fields.add('p20Trial')
        trial = config['p20Trial']
        if (not config.get('workspaceTools') or type(trial) is not dict or not trial
                or set(trial) - {'workerMaxOutputTokens', 'pauseAfterWorkerReceipt'}
                or ('workerMaxOutputTokens' in trial
                    and (type(trial['workerMaxOutputTokens']) is not int
                         or not 16 <= trial['workerMaxOutputTokens'] <= config['maxOutputTokens']))
                or ('pauseAfterWorkerReceipt' in trial
                    and type(trial['pauseAfterWorkerReceipt']) is not bool)):
            raise ValueError('runtime_invalid_p20_trial')
    if 'selectedWork' in config:
        fields.add('selectedWork')
        if config['selectedWork'] is not True or not config.get('contextSelection'):
            raise ValueError('runtime_selected_work_unbound')
    if 'reviewReasoningEffort' in config:
        fields.add('reviewReasoningEffort')
        if config['reviewReasoningEffort']!='none' or 'readTool' in config:
            raise ValueError('runtime_invalid_config')
    if 'reviewProfile' in config:
        fields.add('reviewProfile')
        if config['reviewProfile'] not in ('qa-integration','qa-handoff-receiver','qa-handoff-integration','qa-path-repair') or config.get('reviewReasoningEffort') != 'none' or 'continuation' in config:
            raise ValueError('runtime_invalid_config')
    if 'continuation' in config:
        fields.add('continuation')
        if 'readTool' in config:
            raise ValueError('runtime_invalid_config')
    if type(config) is not dict or set(config) != fields or config['allowStoredResponses'] is not True:
        raise ValueError('runtime_invalid_config')
    for name in ['corePython', 'runLog', 'bindingRequest', 'apiConfig', 'journal']:
        if type(config[name]) is not str or not Path(config[name]).is_absolute():
            raise ValueError('runtime_invalid_config')
    for name, minimum, maximum in [('capMicrousd', 1, 10000000), ('reservationMicrousd', 1, 10000000),
                                  ('maxOutputTokens', 16, 4096), ('maxInputBytes', 1, 100000),
                                  ('deadlineMs', 1000, 120000)]:
        if type(config[name]) is not int or not minimum <= config[name] <= maximum:
            raise ValueError('runtime_invalid_limits')
    if config['reservationMicrousd'] > config['capMicrousd']:
        raise ValueError('runtime_invalid_budget')
    if type(config['prices']) is not dict or not config['prices'] or len(config['prices']) > 50:
        raise ValueError('runtime_invalid_prices')
    for model, price in config['prices'].items():
        if type(model) is not str or not model or type(price) is not dict or not {'input','output'}.issubset(price) or set(price) - {'input','output','cachedInput','cacheWrite','cacheWrite12h'}:
            raise ValueError('runtime_invalid_prices')
        if config.get('readTool') and not {'cachedInput','cacheWrite','cacheWrite12h'}.issubset(price):
            raise ValueError('runtime_tool_pricing_incomplete')
        if any(type(v) is not int or not 0 < v <= 1000000000 for v in price.values()):
            raise ValueError('runtime_invalid_prices')
    if not api_enabled(Path(config['apiConfig'])):
        raise ValueError('runtime_api_disabled')
    return config


def token_cost(payload, price):
    usage = payload.get('usage') or {}
    a, b = usage.get('input_tokens'), usage.get('output_tokens')
    if type(a) is not int or type(b) is not int or min(a,b)<0:
        return None
    details = usage.get('input_tokens_details') or {}
    if not isinstance(details, dict): return None
    cached, writes = details.get('cached_tokens',0), details.get('cache_write_tokens',0)
    if any(type(n) is not int or n<0 for n in [cached,writes]) or cached+writes>a: return None
    write_cost=0
    if writes:
        ttl=details.get('cache_write_tokens_details')
        if not isinstance(ttl,dict): return None
        short,long=ttl.get('ttl_30m_tokens'),ttl.get('ttl_12h_tokens')
        if any(type(n) is not int or n<0 for n in [short,long]) or short+long!=writes: return None
        if short and 'cacheWrite' not in price or long and 'cacheWrite12h' not in price: return None
        write_cost=short*price.get('cacheWrite',0)+long*price.get('cacheWrite12h',0)
    amount=(a-cached-writes)*price['input']+cached*price.get('cachedInput',price['input'])+write_cost+b*price['output']
    return (amount+999999)//1000000


def load_project_module(name):
    folder = str(Path(__file__).resolve().parent)
    if not sys.path or sys.path[0] != folder:
        sys.path.insert(0, folder)
    return import_module(name)


def load_tool_roundtrip():
    return load_project_module('tool_roundtrip')


def run_request(config, request, emit, stopped, transport_factory=ResponsesTransport, inventory=models,
                deliver_result=None, tool_result=None, interrupted=None):
    deadline = time.monotonic() + config['deadlineMs'] / 1000
    validate(config)
    required = {'version', 'sessionId', 'requestId', 'mode', 'model', 'input', 'tools'}
    if type(request) is not dict or set(request) - {'images'} != required:
        raise ValueError('runtime_invalid_request')
    if request['version'] != 1 or request['mode'] != 'normal' or request['tools'] != []:
        raise ValueError('runtime_mode_or_tools_refused')
    for field in ['sessionId', 'requestId']:
        if str(UUID(request[field])) != request[field]:
            raise ValueError('runtime_invalid_identity')
    images = ()
    image_tokens = 0
    if 'images' in request:
        image_support = load_project_module('image_inputs')
        images = image_support.validate_images(request, config)
        image_tokens = image_support.token_allowance(images)
    if config.get('workspaceOrigin'):
        load_tool_roundtrip()
        from response_stop import request_stopped
        from xrefkit_openai_runtime.desktop_host import authenticated_owner
        owner = authenticated_owner()
        if not owner:
            raise ValueError('runtime_recovery_owner_unverified')
        if request_stopped(Path(config['journal']), owner, request['sessionId'], request['requestId']):
            raise ValueError('runtime_cancelled')
    if request['model'] not in inventory(config):
        raise ValueError('runtime_model_unavailable')
    kinds = ['request'] if config.get('contextSelection') else ['agents', 'request']
    if not isinstance(request['input'], list) or len(request['input']) != len(kinds):
        raise ValueError('runtime_invalid_input')
    for item, kind in zip(request['input'], kinds):
        if set(item) != {'role', 'kind', 'text'} or item['role'] != 'user' or item['kind'] != kind or type(item['text']) is not str:
            raise ValueError('runtime_invalid_input')
    text = json.dumps(request['input'], ensure_ascii=False, separators=(',', ':'))
    input_bytes = len(text.encode('utf-8')) + sum(len(image.data) + 128 for image in images)
    if input_bytes > config['maxInputBytes']:
        raise ValueError('runtime_input_limit')
    price = config['prices'][request['model']]
    # At most one token per UTF-8 input byte, plus conservative framing allowance.
    estimate = ((input_bytes + image_tokens + 512) * max(price.get(k, price['input']) for k in ['input','cachedInput','cacheWrite','cacheWrite12h']) + config['maxOutputTokens'] * price['output'] + 999999) // 1000000
    if estimate > config['reservationMicrousd']:
        raise ValueError('runtime_reservation_insufficient')
    def local_gate():
        return not (stopped.is_set() or (interrupted is not None and interrupted.is_set())
                    or time.monotonic() >= deadline)
    if not local_gate():
        raise ValueError('runtime_cancelled_or_deadline')
    reference = binding(config)
    if not local_gate():
        raise ValueError('runtime_cancelled')
    def gate():
        if not local_gate():
            return False
        try:
            if not api_enabled(Path(config['apiConfig'])):
                return False
            pinned(config)
            return True
        except (OSError, ValueError):
            return False
    priced_payload = None

    def cost(payload):
        nonlocal priced_payload
        amount = token_cost(payload, price)
        if amount is not None:
            priced_payload = payload
        return amount
    if config.get('readTool') or config.get('continuation') or config.get('reviewReasoningEffort'):
        module = load_tool_roundtrip()
        if config.get('continuation'):
            return module.continue_review(config,request,reference,gate,cost,emit,deliver_result,parse,deadline)
        if config.get('reviewReasoningEffort'):
            return module.start_review(config,request,reference,gate,cost,emit,deliver_result,parse,deadline)
        def cancel_allowed():
            return time.monotonic() < deadline and api_enabled(Path(config['apiConfig']))
        sequential = config.get('sessionPayload', {}).get('contextFlow') == 'skill_then_xid'
        return module.execute(config, request, reference, gate, cost, emit, tool_result, deliver_result, parse,
                              deadline=deadline, bind_worker=binding, check_binding=pinned,
                              stop_requested=stopped.is_set if sequential or config.get('workspaceTools') else None,
                              cancel_allowed=cancel_allowed, images=images)
    transport = transport_factory(config['project'] or None, cost, min(15, config['deadlineMs']/1000),
                                  max_output_tokens=config['maxOutputTokens'])
    telemetry = load_project_module('runtime_telemetry')
    dispatch = transport.dispatch(lambda _: BudgetQuote(config['purpose'], config['capMicrousd'], config['reservationMicrousd']),
                                  cancel_before=deadline)
    actual = Request(request['requestId'], request['model'], text, reference)
    execution, created = actual.acquire(Path(config['journal']), request['sessionId'], request['requestId'])
    emit({'type': 'runtime.admitted', 'executionId': execution, 'created': created})
    body = {'model': actual.model, 'input': actual.text, 'background': True, 'store': True, 'service_tier': 'default',
            'max_output_tokens': config['maxOutputTokens']}
    emit({'type': 'runtime.prepared', 'sha256': digest(json.dumps(body).encode()), 'model': actual.model})
    outcome = dispatch.execute(Path(config['journal']), execution, actual, gate)
    previous_status = None
    while outcome.get('response_id') and outcome.get('provider_status') in {'queued', 'in_progress'} and gate():
        status = outcome['provider_status']
        if status != previous_status:
            telemetry.emit_provider_pending(emit, request, execution, outcome)
        previous_status = status
        time.sleep(.25)
        receipt = transport.retrieve(outcome['response_id'])
        outcome = dispatch.record_retrieved_receipt(Path(config['journal']), execution, receipt)
    if not gate():
        outcome = dispatch.record_verified_stop(Path(config['journal']), execution, request['sessionId'], request['requestId'])
        emit({'type': 'runtime.stopped', 'executionId': execution, 'outcome': outcome,
              **telemetry.receipt_usage(outcome, priced_payload)})
        raise ValueError('runtime_cancelled_or_deadline')
    pinned(config)
    emit({'type': 'runtime.receipt', 'executionId': execution, 'outcome': outcome,
          **telemetry.receipt_usage(outcome, priced_payload)})
    # Outcome carries only a reference; use Runtime's own recorded delivery/result contract.
    from xrefkit_openai_runtime.desktop_handoff import handoff_result
    delivered = []
    def deliver(_session, _request, text):
        result = {'requestId': request['requestId'], 'mode': request['mode'], 'text': text}
        accepted = deliver_result(result) if deliver_result else True
        if accepted:
            delivered.append(text)
        return accepted
    status = handoff_result(Path(config['journal']), execution, request['sessionId'], request['requestId'], gate, deliver)
    if outcome.get('provider_status') != 'completed' or status != 'handed_off' or len(delivered) != 1:
        raise ValueError('runtime_result_unavailable')
    return {'requestId': request['requestId'], 'mode': request['mode'], 'text': delivered[0]}


def main():
    line = sys.stdin.buffer.raw.readline(1048577)
    if len(line) > 1048576 or not line.endswith(b'\n'):
        raise ValueError('runtime_frame_limit')
    message = parse(line)
    config = validate(message['config'])
    output_lock = threading.Lock()
    def emit(value):
        with output_lock:
            print(json.dumps(value, ensure_ascii=True, allow_nan=False), flush=True)
    if message['operation'] == 'models':
        emit({'type': 'models', 'models': models(config)})
        return
    operation = message['operation']
    if operation not in {'run', 'recover', 'probe_recovery'}:
        raise ValueError('runtime_operation_refused')
    if (operation in {'recover', 'probe_recovery'} and (set(message) != {'operation', 'config'}
            or not config.get('contextSelection') or config.get('scope') != 'project8-context-read'
            or 'sessionPayload' in config or 'workspaceOrigin' not in config)):
        raise ValueError('runtime_operation_refused')
    if operation == 'probe_recovery':
        load_tool_roundtrip()
        import response_recovery
        result = response_recovery.probe(config, binding, lambda: api_enabled(Path(config['apiConfig'])))
        emit({'type': 'recovery_probe', 'result': result})
        return
    if operation == 'run' and ('workspaceOrigin' in config) != ('workspaceTools' in config):
        raise ValueError('runtime_workspace_origin_invalid')
    durable_stop = operation == 'run' and 'workspaceOrigin' in config
    if durable_stop:
        load_tool_roundtrip()
        from response_stop import record_request_stop
    stopped = threading.Event()
    stop_recorded = threading.Event()
    interrupted = threading.Event()
    acknowledged = threading.Event()
    import queue
    tool_results = queue.Queue(maxsize=1)
    control_deadline = time.monotonic() + config['deadlineMs']/1000
    def control():
        try:
            while True:
                line = sys.stdin.buffer.raw.readline(65537)
                if not line or len(line) > 65536 or not line.endswith(b'\n'):
                    interrupted.set()
                    return
                value = parse(line)
                identity = {'requestId': message['request']['requestId']} if operation == 'run' else {}
                if value == {'operation': 'cancel', **identity}:
                    stopped.set()
                    if durable_stop:
                        record_request_stop(Path(config['journal']), message['request']['sessionId'],
                                            identity['requestId'])
                        emit({'type': 'runtime.stop_recorded', **identity})
                        stop_recorded.set()
                    return
                if (operation == 'run' and value.get('operation') == 'tool_result'
                        and value.get('requestId') == identity['requestId']):
                    tool_results.put_nowait(value)
                    continue
                if value == {'operation': 'ack', **identity}:
                    acknowledged.set()
                    if durable_stop:
                        continue
                    return
                interrupted.set()
                return
        except Exception:
            interrupted.set()
    control_thread = threading.Thread(target=control, daemon=True)
    control_thread.start()
    def available():
        return not stopped.is_set() and not interrupted.is_set() and time.monotonic() < control_deadline
    if operation == 'recover':
        module = load_tool_roundtrip()
        import response_recovery
        binding(config)
        delivered = False
        def recovery_delivery(result):
            nonlocal delivered
            delivered = True
            emit({'type': 'recovery', 'result': result})
            return acknowledged.wait(5) and available()
        def recovery_cost(payload, model=None):
            price = config['prices'].get(model or payload.get('model'))
            if price is None and len(config['prices']) == 1:
                price = next(iter(config['prices'].values()))
            return token_cost(payload, price) if price else None
        result = response_recovery.recover(
            config, module.Transport, recovery_cost, parse, binding,
            lambda: available() and api_enabled(Path(config['apiConfig'])),
            control_deadline, deliver=recovery_delivery)
        if not delivered:
            emit({'type': 'recovery', 'result': result})
        return
    def deliver(result):
        emit({'type': 'result', 'result': result})
        return acknowledged.wait(5) and available()
    def tool_result(event):
        emit(event)
        while available():
            try:
                return tool_results.get(timeout=.1)
            except queue.Empty:
                pass
        raise ValueError('runtime_tool_cancelled')
    try:
        run_request(config, message['request'], emit, stopped, deliver_result=deliver, tool_result=tool_result,
                    interrupted=interrupted)
    finally:
        if durable_stop and stopped.is_set():
            control_thread.join(timeout=8)
            if not stop_recorded.is_set():
                raise ValueError('runtime_stop_unconfirmed')



if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # Exceptions may contain paths, credentials or remote payloads; never print them.
        code = str(error) if isinstance(error, ValueError) and str(error).startswith('runtime_') and str(error).replace('_', '').isalnum() else 'runtime_failed'
        detail_keys = {'providerStatus', 'reason', 'refusal', 'httpStatus', 'providerCode',
                       'providerType', 'xRequestId', 'clientRequestId', 'round', 'responseId'}
        details = getattr(error, 'details', {})
        frame = {'type': 'error', 'code': code}
        if type(details) is dict:
            safe = {key: value for key, value in details.items() if key in detail_keys
                    and (type(value) is int or (type(value) is str and len(value) <= 1200))}
            if safe:
                frame['details'] = safe
        print(json.dumps(frame), flush=True)
        sys.exit(1)
