"""Project transport for MCP selection and scoped, journaled workspace calls."""
from contextlib import closing, nullcontext
import hashlib
from http.client import HTTPSConnection
import json
import os
import re
from pathlib import Path
import time
from uuid import UUID, uuid4, uuid5
import sqlite3

from xrefkit_openai_runtime.desktop_admission import Request
from xrefkit_openai_runtime.desktop_dispatch import BudgetQuote, DesktopDispatch, GenerationNotSent, ProviderReceipt
from xrefkit_openai_runtime.desktop_host import authenticated_owner
from xrefkit_openai_runtime.desktop_handoff import handoff_result
from response_errors import HTTPResponseError, ResponseError, bounded_retry, correlation_id, error_token, refusal_text
from runtime_telemetry import emit_provider_pending, receipt_usage
from image_inputs import token_allowance, user_content

XID = 'C3A1F78D9B22'
DOCUMENT_HASH = 'd714cf143ab86878b1bce0708707cb595fef5ee5aa614f033735bfbe689ffcb6'
TOOL = {'type': 'function', 'name': 'read_public_startup',
        'description': 'Read the public XRefKit startup contract by XID.', 'strict': True,
        'parameters': {'type': 'object', 'properties': {'xid': {'type': 'string', 'enum': [XID]}},
                       'required': ['xid'], 'additionalProperties': False}}

KNOWLEDGE_TOOL = {
    'type': 'function',
    'name': 'get_document_by_xid',
    'description': 'Retrieve one needed XRefKit reference linked from the selected Skill by XID.',
    'strict': True,
    'parameters': {
        'type': 'object',
        'properties': {'xid': {'type': 'string', 'pattern': '^[A-F0-9]{12}$'}},
        'required': ['xid'],
        'additionalProperties': False,
    },
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def sha(value):
    return hashlib.sha256(value).hexdigest()


def proposal(payload, parse, selection=None, *, sequential=False):
    validate_output(payload)
    refuse_model_decline(payload)
    calls = [x for x in payload.get('output', []) if x.get('type') == 'function_call']
    if len(calls) != 1:
        raise ValueError('runtime_tool_count_refused')
    call = calls[0]
    tool = selection['tool'] if selection else TOOL
    if call.get('name') != tool['name'] or not isinstance(call.get('call_id'), str) or not re.fullmatch(r'call_[A-Za-z0-9_-]{1,195}', call['call_id']):
        raise ValueError('runtime_tool_refused')
    arguments = parse(call.get('arguments', ''))
    if sequential:
        if (call.get('status') not in (None, 'completed')
                or not isinstance(arguments, dict) or set(arguments) != {'skill_id'}
                or arguments['skill_id'] not in [entry['id'] for entry in selection['skills']]):
            raise ValueError('runtime_tool_arguments_refused')
    elif selection:
        if (not isinstance(arguments, dict) or set(arguments) != {'skill', 'xids'}
                or arguments['skill'] not in [entry['id'] for entry in selection['skills']]
                or not isinstance(arguments['xids'], list) or len(arguments['xids']) > 3
                or any(not isinstance(xid, str) or xid not in [d['xid'] for d in selection['documents']]
                       for xid in arguments['xids'])
                or len(set(arguments['xids'])) != len(arguments['xids'])):
            raise ValueError('runtime_tool_arguments_refused')
    elif arguments != {'xid': XID}:
        raise ValueError('runtime_tool_arguments_refused')
    return call


def checked_context(selection, arguments, output):
    if not isinstance(output, dict) or set(output) != {'skill', 'documents'} or not isinstance(output['documents'], list):
        raise ValueError('runtime_tool_result_mismatch')
    skill = next(entry for entry in selection['skills'] if entry['id'] == arguments['skill'])
    documents = {entry['xid']: entry for entry in selection['documents']}
    if len(output['documents']) != len(arguments['xids']):
        raise ValueError('runtime_tool_result_mismatch')

    def check(value, entry, skill_id=None):
        keys = {'xid', 'content', 'contentHash'} | ({'id'} if skill_id else set())
        if (not isinstance(value, dict) or set(value) != keys or value['xid'] != entry['xid']
                or (skill_id and value.get('id') != skill_id)
                or not isinstance(value['content'], str) or value['contentHash'] != entry['sha256']
                or sha(value['content'].encode()) != entry['sha256']):
            raise ValueError('runtime_tool_result_mismatch')

    check(output['skill'], skill, skill['id'])
    for value, xid in zip(output['documents'], arguments['xids']):
        check(value, documents[xid])



def checked_work_files(files):
    expected = ['chat-view.js', '2026-11-28_check_chat_keyboard.cjs']
    if not isinstance(files, list) or len(files) != len(expected):
        raise ValueError('runtime_selected_work_unbound')
    for entry, name in zip(files, expected):
        if (not isinstance(entry, dict) or set(entry) != {'path', 'sha256', 'text'}
                or entry['path'] != name or not isinstance(entry['text'], str)
                or len(entry['text'].encode()) > 20000 or sha(entry['text'].encode()) != entry['sha256']):
            raise ValueError('runtime_selected_work_unbound')
    return files


def validate_output(p):
    if not isinstance(p, dict) or not isinstance(p.get('output', []), list):
        raise OSError('provider receipt shape')
    for item in p.get('output', []):
        if not isinstance(item, dict):
            raise OSError('provider output shape')
        if item.get('type') == 'message':
            if not isinstance(item.get('content'), list):
                raise OSError('provider message shape')
            for part in item['content']:
                if not isinstance(part, dict) or (part.get('type') == 'output_text' and not isinstance(part.get('text'), str)):
                    raise OSError('provider content shape')
    usage = p.get('usage')
    if usage is not None and (not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ['input_tokens', 'output_tokens'])):
        raise OSError('provider usage shape')


def response_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'resp_[A-Za-z0-9_-]{1,200}', value):
        raise OSError('provider receipt identity')
    return value



WORKSPACE_TOOLS = {
    'read_workspace_file': {'path': str, 'start_line': int, 'end_line': int},
    'apply_workspace_edits': {'path': str, 'sha256': str, 'edits': list},
    'run_workspace_test': {'test_id': str, 'sha256': str},
}
WORKSPACE_GENERATIONS = 9


def validate_workspace_tools(tools):
    if not isinstance(tools, list) or len(tools) != len(WORKSPACE_TOOLS):
        raise ValueError('runtime_workspace_tools_invalid')
    declared = set()
    for tool in tools:
        if not isinstance(tool, dict) or set(tool) != {'type', 'name', 'description', 'strict', 'parameters'}:
            raise ValueError('runtime_workspace_tools_invalid')
        name, schema = tool['name'], tool['parameters']
        if (not isinstance(name, str) or name not in WORKSPACE_TOOLS or name in declared
                or tool['type'] != 'function' or tool['strict'] is not True
                or not isinstance(tool['description'], str) or not isinstance(schema, dict)
                or schema.get('type') != 'object' or schema.get('additionalProperties') is not False
                or not isinstance(schema.get('properties'), dict) or not isinstance(schema.get('required'), list)
                or set(schema['properties']) != set(WORKSPACE_TOOLS[name])
                or sorted(schema['required']) != sorted(WORKSPACE_TOOLS[name])):
            raise ValueError('runtime_workspace_tools_invalid')
        declared.add(name)
    return tools


def workspace_proposal(payload, parse, *, knowledge=False):
    validate_output(payload)
    refuse_model_decline(payload)
    calls = []
    for item in payload.get('output', []):
        kind = item.get('type')
        if kind == 'function_call':
            calls.append(item)
        elif kind == 'message':
            if item.get('role') != 'assistant' or item.get('status') not in (None, 'completed') or any(
                    part.get('type') != 'output_text' for part in item['content']):
                raise ValueError('runtime_workspace_output_refused')
        elif kind != 'reasoning':
            raise ValueError('runtime_workspace_output_refused')
    if not calls:
        return None
    if len(calls) != 1:
        raise ValueError('runtime_tool_count_refused')
    call = calls[0]
    name, call_id = call.get('name'), call.get('call_id')
    tool_arguments = {KNOWLEDGE_TOOL['name']: {'xid': str}} if knowledge else WORKSPACE_TOOLS
    if (not isinstance(name, str) or name not in tool_arguments or not isinstance(call_id, str)
            or not re.fullmatch(r'call_[A-Za-z0-9_-]{1,195}', call_id)
            or call.get('status') not in (None, 'completed')):
        raise ValueError('runtime_tool_refused')
    raw = call.get('arguments')
    if not isinstance(raw, str) or len(raw.encode()) > 20000:
        raise ValueError('runtime_tool_arguments_refused')
    try:
        arguments = parse(raw)
    except (ValueError, TypeError) as error:
        raise ValueError('runtime_tool_arguments_refused') from error
    expected = tool_arguments[name]
    if (not isinstance(arguments, dict) or set(arguments) != set(expected)
            or any(type(arguments[key]) is not kind for key, kind in expected.items())):
        raise ValueError('runtime_tool_arguments_refused')
    if knowledge and not re.fullmatch(r'[A-F0-9]{12}', arguments['xid']):
        raise ValueError('runtime_tool_arguments_refused')
    if name == 'apply_workspace_edits' and (not 1 <= len(arguments['edits']) <= 10 or any(
            not isinstance(edit, dict) or set(edit) != {'find', 'replace'}
            or type(edit['find']) is not str or type(edit['replace']) is not str
            for edit in arguments['edits'])):
        raise ValueError('runtime_tool_arguments_refused')
    return call_id, name, arguments


def refuse_model_decline(payload):
    for item in payload.get('output', []):
        if item.get('type') == 'message':
            for part in item['content']:
                if part.get('type') == 'refusal':
                    raise ResponseError('runtime_provider_refusal', {
                        'refusal': refusal_text(part.get('refusal'))
                    })


class RoundEvidence:
    def __init__(self, journal, request_id, round_index, images=()):
        self.directory = journal.parent
        self.prefix = f'{request_id}-round-{round_index}'
        self.sequence = 0
        self.images = images

    def write(self, suffix, raw):
        with (self.directory / f'{self.prefix}-{suffix}.json').open('xb') as stream:
            stream.write(raw)

    def api_request(self, raw, *, continued):
        if self.images:
            raw = encode({'wireBodySha256': sha(raw), 'wireBodyBytes': len(raw),
                          'imagesSource': 'previous_response' if continued else 'request',
                          'images': [image.metadata() for image in self.images]})
        self.write('api-request', raw)

    def response(self, suffix, raw):
        if self.images:
            raw = encode({'wireBodySha256': sha(raw), 'wireBodyBytes': len(raw)})
        self.write(suffix, raw)

    def wire_response(self, method, status, raw):
        self.sequence += 1
        self.response(f'wire-{self.sequence}-{method.lower()}-http-{status}', raw)

    def http_event(self, event):
        with (self.directory / f'{self.prefix}-http.jsonl').open('ab') as stream:
            stream.write(encode(event) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())


def provider_details(outcome, transport, round_index=None):
    details = dict(getattr(transport, 'correlation', {}))
    if round_index is not None:
        details['round'] = round_index
    if outcome.get('response_id'):
        details['responseId'] = outcome['response_id']
    status = outcome.get('provider_status')
    if status:
        details['providerStatus'] = status
    payload = transport.payload or {}
    if status == 'incomplete':
        incomplete = payload.get('incomplete_details')
        if isinstance(incomplete, dict):
            reason = error_token(incomplete.get('reason'))
            if reason:
                details['reason'] = reason
    if status == 'failed':
        error = payload.get('error')
        if isinstance(error, dict):
            code = error_token(error.get('code'))
            if code:
                details['providerCode'] = code
    failure = getattr(transport, 'http_error', None)
    if failure is not None:
        details.update(failure.details)
    return details


def require_workspace_completion(outcome, transport, round_index=None):
    status = outcome.get('provider_status')
    if status == 'completed' and transport.payload:
        return
    details = provider_details(outcome, transport, round_index)
    if status in {'incomplete', 'failed', 'cancelled'}:
        raise ResponseError('runtime_provider_' + status, details)
    reason = outcome.get('reason')
    if reason in {'budget_exceeded', 'budget_unconfirmed'}:
        raise ResponseError('runtime_' + reason, details)
    failure = getattr(transport, 'http_error', None)
    if failure is not None:
        raise ResponseError(str(failure), details)
    if transport.http_status not in (None, 200):
        raise ResponseError('runtime_provider_http_error', details)
    raise ResponseError('runtime_provider_outcome_unconfirmed', details)


class Transport:
    def __init__(self, config, body, cost, parse):
        self.config, self.body, self.cost, self.parse = config, body, cost, parse
        self.payload = None
        self.raw = None
        self.http_status = None
        self.http_error = None
        self.correlation = {}
        self.capture_response = None
        self.capture_http = None
        self.observe_create_send = None
        self.observe_create_receipt = None
        self.observe_retry = None
        self.deadline = None
        self.gate = lambda: True
        self.cancel_gate = lambda: True

    def request(self, method, path, body=None, expected=None):
        self.http_status = None
        self.http_error = None
        self.correlation = {'clientRequestId': str(uuid4())}
        key = os.environ.get('OPENAI_API_KEY', '').strip()
        if not key:
            raise ValueError('runtime_credential_missing')
        headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                   'X-Client-Request-Id': self.correlation['clientRequestId']}
        if self.config['project']:
            headers['OpenAI-Project'] = self.config['project']
        operation = 'get' if method == 'GET' else 'cancel' if expected else 'create'
        if self.capture_http:
            self.capture_http({'phase': 'request', 'operation': operation, **self.correlation,
                               'responseId': expected})
        timeout = 15 if self.deadline is None else max(0.05, min(15, self.deadline - time.monotonic()))
        with closing(HTTPSConnection('api.openai.com', timeout=timeout)) as connection:
            if operation == 'create' and self.deadline is not None:
                # A failing connect has not invoked the Responses endpoint.
                try:
                    connection.connect()
                except OSError as error:
                    raise GenerationNotSent() from error
                if not self.gate():
                    raise GenerationNotSent()
            if operation == 'create' and self.observe_create_send:
                try:
                    recorded = self.observe_create_send(self.correlation['clientRequestId'])
                except (OSError, sqlite3.Error, ValueError) as error:
                    raise GenerationNotSent() from error
                if not recorded or not self.gate():
                    raise GenerationNotSent()
            encoded_body = encode(body) if body is not None else None
            connection.request(method, path, body=encoded_body, headers=headers)
            response = connection.getresponse()
            self.http_status = response.status
            request_id = correlation_id(response.getheader('x-request-id'))
            if request_id:
                self.correlation['xRequestId'] = request_id
            raw = response.read(2097153)
            if len(raw) > 2097152:
                raise OSError('provider outcome unconfirmed')
            if self.capture_response:
                self.capture_response(method, response.status, raw)
            if response.status != 200:
                try:
                    error_payload = self.parse(raw)
                except (ValueError, UnicodeError):
                    error_payload = None
                self.http_error = HTTPResponseError(response.status, error_payload,
                                                   response.getheader('Retry-After'), self.correlation)
                if self.capture_http:
                    self.capture_http({'phase': 'response', 'operation': operation, 'responseId': expected,
                                       **self.http_error.details, 'classification': str(self.http_error),
                                       'retryAfterSeconds': self.http_error.retry_after})
                raise self.http_error
        try:
            p = self.parse(raw)
        except (ValueError, UnicodeError) as error:
            raise OSError('provider receipt shape') from error
        if not isinstance(p, dict):
            raise OSError('provider receipt shape')
        response_id(p.get('id'))
        if (expected and expected != p['id']) or p.get('status') not in {'queued','in_progress','completed','failed','incomplete','cancelled'}:
            raise OSError('provider receipt mismatch')
        if operation == 'create' and self.observe_create_receipt and p.get('object') == 'response' and p.get('background') is True:
            try:
                self.observe_create_receipt(p['id'], p.get('model'), self.correlation['clientRequestId'],
                                            request_id, p['status'], sha(encoded_body))
            except (sqlite3.Error, ValueError) as error:
                raise OSError('provider receipt association unavailable') from error
        validate_output(p)
        self.payload = p
        self.raw = raw
        if self.capture_http:
            self.capture_http({'phase': 'response', 'operation': operation, **self.correlation,
                               'responseId': p['id'], 'providerStatus': p['status'], 'httpStatus': 200})
        text = ''.join(c.get('text','') for x in p.get('output',[]) if x.get('type') == 'message' and x.get('role') == 'assistant' for c in x.get('content',[]) if c.get('type') == 'output_text')
        return ProviderReceipt(p['id'], p['status'], self.cost(p), text or None, p.get('background') is True)

    def submit(self, execution, request):
        return self.request('POST', '/v1/responses', self.body)

    def retrieve(self, response_id):
        path = '/v1/responses/' + globals()['response_id'](response_id)
        return self._retry_lookup('retrieve', lambda: self.request('GET', path, expected=response_id), self.gate)

    def cancel(self, response_id):
        path = '/v1/responses/' + globals()['response_id'](response_id) + '/cancel'
        return self._retry_lookup('cancel', lambda: self.request('POST', path, expected=response_id), self.cancel_gate)

    def _retry_lookup(self, operation, invoke, allowed):
        if self.deadline is None:
            return invoke()
        attempt = 0

        def observed():
            nonlocal attempt
            finish = None
            if attempt and self.observe_retry:
                finish = self.observe_retry(operation, str(self.http_error))
            attempt += 1
            try:
                receipt = invoke()
            except (OSError, ValueError) as error:
                if finish:
                    finish('Failed', str(error))
                raise
            if finish:
                finish('Completed')
            return receipt

        return bounded_retry(observed, allowed=allowed, deadline=self.deadline)


def continue_review(config, request, reference, gate, cost, emit, deliver_result, parse, deadline,
                    transport_factory=Transport):
    """One host-authorized continuation of this role's already completed text request."""
    c = config['continuation']
    if not isinstance(c, dict) or set(c) != {'responseId', 'originalInput', 'originalResultSha256'} or not isinstance(c['originalInput'], list):
        raise ValueError('runtime_context_invalid')
    rid = response_id(c['responseId'])
    journal = Path(config['journal'])
    original = json.dumps(c['originalInput'], ensure_ascii=False, separators=(',', ':'))
    if len(original.encode()) > config['maxInputBytes'] or not gate():
        raise ValueError('runtime_context_refused')
    prior_text = encode(review_body(config, request, original)).decode() if config.get('reviewReasoningEffort') else original
    prior = Request(request['requestId'], request['model'], prior_text, reference)
    execution, _ = prior.acquire(journal, request['sessionId'], request['requestId'], existing_only=True)
    with closing(sqlite3.connect(journal)) as db:
        row = db.execute('SELECT response_id,provider_status FROM desktop_submission_v1 WHERE execution=?', (execution,)).fetchone()
        if row != (rid, 'completed'):
            raise ValueError('runtime_context_origin_refused')
        output = db.execute('SELECT result_text FROM desktop_result_v1 WHERE execution=?', (execution,)).fetchone()
    if row != (rid, 'completed') or output is None or sha(output[0].encode()) != c['originalResultSha256']:
        raise ValueError('runtime_context_origin_refused')
    text = json.dumps(request['input'], ensure_ascii=False, separators=(',', ':'))
    body = review_body(config, request, text, rid)
    encoded = encode(body)
    price = config['prices'][request['model']]
    # Prior output is bounded by the configured output cap; conservatively charge its UTF8 ceiling.
    tokens = len(encoded) + len(prior_text.encode()) + config['maxOutputTokens'] * 4 + 1024
    estimate = (tokens * max(price.get(k, price['input']) for k in ['input','cachedInput','cacheWrite','cacheWrite12h']) + config['maxOutputTokens'] * price['output'] + 999999)//1000000
    if len(encoded)>config['maxInputBytes'] or estimate>config['reservationMicrousd']:
        raise ValueError('runtime_reservation_insufficient')
    actual = Request(str(uuid5(UUID(request['requestId']), 'review-context-continuation')), request['model'], encoded.decode(), reference)
    return _run_review(config, request, actual, body, gate, cost, emit, deliver_result, parse, deadline, transport_factory)


def review_body(config, request, text, previous=None):
    body={'model':request['model'],'background':True,'store':True,'service_tier':'default','max_output_tokens':config['maxOutputTokens'],'input':text}
    if config.get('reviewReasoningEffort')=='none':
        body['reasoning']={'effort':'none'}
        schema=json.loads(Path(__file__).with_name(({'qa-integration':'qa-integration.schema.json','qa-handoff-receiver':'qa-handoff-receiver.schema.json','qa-handoff-integration':'qa-handoff-integration.schema.json','qa-path-repair':'qa-path-repair.schema.json'}.get(config.get('reviewProfile'),'review-context.schema.json'))).read_text(encoding='utf-8'))
        body['text']={'format':{'type':'json_schema','name':({'qa-integration':'bounded_qa_integration_v2','qa-handoff-receiver':'bounded_handoff_receiver','qa-handoff-integration':'bounded_handoff_reintegration','qa-path-repair':'bounded_trial_path_repair'}.get(config.get('reviewProfile'),'bounded_review_context')),'strict':True,'schema':schema}}
    if previous:
        body['previous_response_id']=previous
    return body


def start_review(config, request, reference, gate, cost, emit, deliver_result, parse, deadline, transport_factory=Transport):
    text=json.dumps(request['input'],ensure_ascii=False,separators=(',',':'))
    body=review_body(config,request,text)
    actual=Request(request['requestId'],request['model'],encode(body).decode(),reference)
    return _run_review(config,request,actual,body,gate,cost,emit,deliver_result,parse,deadline,transport_factory)


def _run_review(config, request, actual, body, gate, cost, emit, deliver_result, parse, deadline, transport_factory):
    if not gate():
        raise ValueError('runtime_cancelled')
    encoded=encode(body)
    price=config['prices'][request['model']]
    estimate=((len(encoded)+1024)*max(price.get(k,price['input']) for k in ['input','cachedInput','cacheWrite','cacheWrite12h'])+config['maxOutputTokens']*price['output']+999999)//1000000
    if len(encoded)>config['maxInputBytes'] or estimate>config['reservationMicrousd']:
        raise ValueError('runtime_reservation_insufficient')
    journal=Path(config['journal'])
    execution, created = actual.acquire(journal, request['sessionId'], request['requestId'])
    if not created:
        raise ValueError('runtime_reconcile_required')
    transport = transport_factory(config, body, cost, parse)
    dispatch = DesktopDispatch(lambda _:BudgetQuote(config['purpose'],config['capMicrousd'],config['reservationMicrousd']),transport.submit,cancel=transport.cancel,retrieve=transport.retrieve,cancel_before=deadline)
    emit({'type':'runtime.prepared','sha256':sha(encode(body))})
    outcome = dispatch.execute(journal, execution, actual, gate)
    previous_status = None
    while outcome.get('provider_status') in {'queued','in_progress'} and gate():
        status = outcome['provider_status']
        if status != previous_status:
            emit_provider_pending(emit, request, execution, outcome)
        previous_status = status
        time.sleep(.25)
        outcome=dispatch.record_retrieved_receipt(journal,execution,transport.retrieve(outcome['response_id']))
    if not gate():
        dispatch.record_verified_stop(journal,execution,request['sessionId'],request['requestId'])
        raise ValueError('runtime_cancelled')
    emit({'type':'runtime.receipt','executionId':execution,'outcome':outcome,
          **receipt_usage(outcome, getattr(transport, 'payload', None))})
    if outcome.get('provider_status')!='completed' or not transport.payload or any(x.get('type')=='function_call' for x in transport.payload.get('output',[])):
        raise ValueError('runtime_result_unavailable')
    accepted=[]
    def deliver(_session,_request,text):
        result={'requestId':request['requestId'],'mode':'normal','text':text}
        if deliver_result(result):
            accepted.append(result)
            return True
        return False
    if handoff_result(journal,execution,request['sessionId'],request['requestId'],gate,deliver)!='handed_off' or len(accepted)!=1:
        raise ValueError('runtime_result_unavailable')
    return accepted[0]


def execute(config, request, reference, gate, cost, emit, tool_result, deliver_result, parse,
            transport_factory=Transport, deadline=None, bind_worker=None, check_binding=None,
            stop_requested=None, cancel_allowed=None, images=()):
    deadline = deadline if deadline is not None else time.monotonic() + config['deadlineMs']/1000
    if request['mode'] != 'normal' or request['tools'] != []:
        raise ValueError('runtime_mode_or_tools_refused')
    selection = config.get('contextSelection')
    tool = selection['tool'] if selection else TOOL
    original = request['input'][0]['text'] if selection else json.dumps(request['input'], ensure_ascii=False, separators=(',', ':'))
    common = {'model': request['model'], 'background': True, 'store': True, 'service_tier': 'default',
              'max_output_tokens': config['maxOutputTokens']}
    body = {**common, 'input': original, 'tools': [tool], 'parallel_tool_calls': False,
            'tool_choice': 'required' if selection else {'type': 'function', 'name': tool['name']}}
    session = config.get('sessionPayload')
    sequential = session is not None and session.get('contextFlow') == 'skill_then_xid'
    selected_work = config.get('selectedWork', False)
    workspace_tools = config.get('workspaceTools')
    trial = config.get('p20Trial', {})
    if sequential and (not selection or selected_work or workspace_tools is not None):
        raise ValueError('runtime_session_invalid_payload')
    owner = None
    if workspace_tools is not None:
        validate_workspace_tools(workspace_tools)
        if not session or not selection or selected_work:
            raise ValueError('runtime_workspace_tools_invalid')
        owner = authenticated_owner()
        if owner is None:
            raise ValueError('runtime_recovery_owner_unverified')
        import response_recovery
    if selected_work and not session:
        raise ValueError('runtime_selected_work_unbound')
    worker_settings = None
    worker_reference = None
    initial_messages = []
    if session:
        initial_messages = [{'role':'developer','content':encode(session['startup']).decode()}]
        if session['previous'] is not None:
            initial_messages.append({'role':'assistant','content':session['previous']})
        initial_messages.append({'role':'user','content':user_content(original, images)})
        body['input'] = initial_messages
    def round_gate():
        if not gate():
            return False
        if worker_settings is not None:
            try:
                check_binding(worker_settings)
            except (OSError, ValueError):
                return False
        return True
    previous_bytes = 0
    image_tokens = token_allowance(images)
    journal = Path(config['journal'])
    seen_tool_calls = set()
    seen_responses = set()
    seen_xids = set()
    context_step = None
    rounds = WORKSPACE_GENERATIONS if workspace_tools or sequential else 2

    def continue_with_context(call_id, name, value):
        nonlocal body, previous_bytes, context_step
        provider_id = outcome['response_id']
        output_text = encode(value)
        if len(output_text) > 60000:
            raise ValueError('runtime_tool_result_mismatch')
        previous_bytes += len(encoded) + len(encode(transport.payload))
        context_step = {
            'originatingResponseId': provider_id, 'callId': call_id, 'name': name,
            'xid': value['xid'], 'status': value.get('status', 'ok'),
        }
        if 'contentHash' in value:
            context_step['contentHash'] = value['contentHash']
        body = {
            **common, 'previous_response_id': provider_id,
            'input': [{'type': 'function_call_output', 'call_id': call_id, 'output': output_text.decode()}],
            'tools': [KNOWLEDGE_TOOL], 'tool_choice': 'auto', 'parallel_tool_calls': False,
        }

    def user_stopped():
        return stop_requested() if stop_requested is not None else not round_gate()

    def record_round(value):
        if workspace_tools:
            record = {**getattr(transport, 'correlation', {}), **value}
            if transport.http_status is not None:
                record['httpStatus'] = transport.http_status
            response_recovery.record(config, request, execution, round_index,
                                     worker_settings or config, record,
                                     recoverable=round_index > 0)

    def finish_stop():
        stopped_outcome = dispatch.record_verified_stop(
            journal, execution, request['sessionId'], request['requestId'])
        record_round(stopped_outcome)
        details = provider_details(stopped_outcome, transport, round_index)
        emit({'type': 'runtime.stopped', 'requestId': request['requestId'], 'executionId': execution,
              'outcome': stopped_outcome, **details,
              **receipt_usage(stopped_outcome, getattr(transport, 'payload', None))})
        raise ResponseError('runtime_cancelled', details)

    def await_tool(event):
        try:
            result = tool_result(event)
        except (OSError, ValueError):
            if user_stopped():
                finish_stop()
            raise
        if user_stopped():
            finish_stop()
        return result

    def record_create_receipt(provider_id, model, client_id, provider_request_id, status, sent_sha):
        trace = None
        if round_index == 1:
            if sent_sha != sha(encoded):
                raise ValueError('runtime_context_evidence_invalid')
            trace = {
                'callId': call['call_id'], 'skill': output['skill']['id'],
                'skillXid': output['skill']['xid'], 'skillHash': output['skill']['contentHash'],
                'documents': [{'xid': doc['xid'], 'sha256': doc['contentHash']} for doc in output['documents']],
                'bodySha256': sent_sha,
            }
        recorded = response_recovery.record_create_receipt(
            config, request, execution, provider_id, model, client_id, provider_request_id, status, context=trace)
        if trace is None:
            return
        if not recorded:
            raise ValueError('runtime_context_evidence_invalid')
        emit({
            'type': 'runtime.context_accepted', 'requestId': request['requestId'],
            'sessionId': request['sessionId'], 'executionId': execution,
            'responseId': provider_id, 'providerStatus': status, **trace,
        })

    def record_context_step(provider_id, model, client_id, provider_request_id, status, sent_sha):
        if sent_sha != sha(encoded):
            raise ValueError('runtime_context_evidence_invalid')
        event = {
            'type': 'runtime.context_step', 'requestId': request['requestId'],
            'executionId': execution, 'responseId': provider_id, 'providerStatus': status,
            'bodySha256': sent_sha, 'round': round_index, **context_step,
        }
        evidence.http_event({
            'phase': 'context_accepted', 'clientRequestId': client_id,
            'xRequestId': provider_request_id, **event,
        })
        emit(event)

    for round_index in range(rounds):
        if not round_gate():
            raise ValueError('runtime_cancelled')
        encoded = encode(body)
        price = config['prices'][request['model']]
        estimate = ((len(encoded) + previous_bytes + image_tokens + 1024) * max(price.get(k, price['input']) for k in ['input','cachedInput','cacheWrite','cacheWrite12h']) + body['max_output_tokens'] * price['output'] + 999999) // 1000000
        counted_input = len(encoded) + previous_bytes if workspace_tools or sequential else len(encoded)
        if counted_input > config['maxInputBytes'] or estimate > config['reservationMicrousd']:
            raise ValueError('runtime_reservation_insufficient')
        round_id = str(uuid5(UUID(request['requestId']), 'tool-round-' + str(round_index)))
        actual = Request(round_id, request['model'], encoded.decode(), worker_reference or reference)
        execution, created = actual.acquire(journal, request['sessionId'], request['requestId'], owner=owner)
        if not created:
            raise ValueError('runtime_reconcile_required')
        transport = transport_factory(config, body, cost, parse)
        retry_index = 0

        def observe_retry(operation, reason):
            nonlocal retry_index
            retry_index += 1
            event = {'type': 'runtime.retry', 'round': round_index, 'sequence': retry_index,
                     'operation': operation}
            emit({**event, 'state': 'Running', 'reason': reason})

            def finish_retry(state, final_reason=None):
                emit({**event, 'state': state, 'reason': final_reason})

            return finish_retry

        evidence = RoundEvidence(journal, request['requestId'], round_index, images) if workspace_tools or sequential else None
        if evidence:
            evidence.api_request(encoded, continued='previous_response_id' in body)
            transport.capture_response = evidence.wire_response
            transport.capture_http = evidence.http_event
            transport.deadline = deadline
            transport.gate = round_gate
            transport.cancel_gate = cancel_allowed or (lambda: True)
            if workspace_tools:
                transport.observe_create_send = lambda client_id: response_recovery.record_create_send(
                    config, request, execution, client_id)
                transport.observe_create_receipt = record_create_receipt
            elif context_step is not None:
                transport.observe_create_receipt = record_context_step
            transport.observe_retry = observe_retry
        dispatch = DesktopDispatch(lambda _: BudgetQuote(config['purpose'], config['capMicrousd'], config['reservationMicrousd']),
                                   transport.submit, cancel=transport.cancel, retrieve=transport.retrieve,
                                   cancel_before=deadline)
        emit({'type':'runtime.prepared','sha256':sha(encoded),'round':round_index})
        record_round({})
        original_create = response_recovery.original_create(journal, execution) if workspace_tools else nullcontext()
        with original_create:
            outcome = dispatch.execute(journal, execution, actual, round_gate)
            record_round(outcome)
            if (evidence and outcome.get('provider_status') == 'not_submitted'
                    and outcome.get('attempt_id') and round_gate()):
                finish_retry = observe_retry('create', 'runtime_provider_not_submitted')
                try:
                    outcome = dispatch.execute(journal, execution, actual, round_gate, retry_of=outcome['attempt_id'])
                except (OSError, ValueError):
                    finish_retry('Failed', 'runtime_failed')
                    raise
                if outcome.get('response_id') and outcome.get('provider_status') not in {None, 'not_submitted'}:
                    finish_retry('Completed')
                else:
                    failed = outcome.get('provider_status') == 'not_submitted'
                    finish_retry('Failed' if failed else 'Unknown',
                                 'runtime_provider_not_submitted' if failed else 'runtime_provider_outcome_unconfirmed')
                record_round(outcome)
        polling_error = None
        try:
            emit_provider_pending(emit, request, execution, outcome, round_index)
            if (evidence and outcome.get('response_id') and outcome.get('provider_status') in {'queued', 'in_progress'}
                    and round_index == 1 and trial.get('pauseAfterWorkerReceipt') and round_gate()):
                raise ResponseError('runtime_recovery_pending', provider_details(outcome, transport, round_index))
            while outcome.get('provider_status') in {'queued','in_progress'} and round_gate():
                previous_status = outcome['provider_status']
                time.sleep(.25)
                if not round_gate():
                    break
                receipt = transport.retrieve(outcome['response_id'])
                outcome = dispatch.record_retrieved_receipt(journal, execution, receipt)
                if outcome.get('provider_status') != previous_status:
                    emit_provider_pending(emit, request, execution, outcome, round_index)
            if user_stopped():
                finish_stop()
        except OSError as error:
            if not evidence:
                raise
            if user_stopped():
                finish_stop()
            polling_error = error
            record_round(outcome)
        finally:
            # Each wire body is preserved as read. This copy identifies the latest parsed receipt.
            if evidence and transport.raw is not None:
                evidence.response('api-response', transport.raw)
        record_round(outcome)
        if polling_error is not None:
            emit({'type':'runtime.receipt','requestId':request['requestId'],'executionId':execution,
                  'outcome':outcome,'round':round_index,
                  **receipt_usage(outcome, getattr(transport, 'payload', None))})
            failure = getattr(transport, 'http_error', None)
            raise ResponseError(str(failure) if failure else 'runtime_provider_outcome_unconfirmed',
                                provider_details(outcome, transport, round_index)) from polling_error
        if not round_gate():
            pending = outcome.get('response_id') and not sequential
            raise ResponseError('runtime_recovery_pending' if pending else 'runtime_provider_outcome_unconfirmed',
                                provider_details(outcome, transport, round_index))
        emit({'type':'runtime.receipt','requestId':request['requestId'],'executionId':execution,
                  'outcome':outcome,'round':round_index,
              **receipt_usage(outcome, getattr(transport, 'payload', None))})
        if evidence:
            require_workspace_completion(outcome, transport, round_index)
            if outcome['response_id'] in seen_responses:
                raise ValueError('runtime_tool_correlation')
            seen_responses.add(outcome['response_id'])
        if outcome.get('provider_status') != 'completed' or not transport.payload:
            raise ValueError('runtime_result_unavailable')
        if selected_work:
            response_file = journal.parent / f"{request['requestId']}-round-{round_index}-api-response.json"
            with response_file.open('xb') as stream:
                stream.write(transport.raw)
        if round_index == 0:
            call = proposal(transport.payload, parse, selection, sequential=sequential)
            arguments = parse(call['arguments'])
            event = {'type':'runtime.tool','requestId':request['requestId'],'executionId':execution,
                     'responseId':outcome['response_id'],'callId':call['call_id'],'name':tool['name'],
                     'arguments':arguments,'schemaSha256':sha(encode(tool))}
            result = await_tool(event)
            if (not gate() or not isinstance(result, dict) or result.get('callId') != call['call_id']
                    or result.get('requestId') != request['requestId']
                    or (sequential and (set(result) != {'operation', 'requestId', 'responseId', 'callId', 'output'}
                        or result['operation'] != 'tool_result' or result['responseId'] != event['responseId']))):
                raise ValueError('runtime_tool_correlation')
            output = result.get('output')
            if session:
                expected = {'skill', 'documents', 'worker'} | ({'work'} if selected_work else set())
                if not isinstance(output, dict) or set(output) != expected:
                    raise ValueError('runtime_session_invalid_worker')
                work_files = checked_work_files(output.pop('work')) if selected_work else None
                worker = output.pop('worker')
                if (not isinstance(worker, dict) or set(worker) != {'runLog','bindingRequest','runSha256','requestSha256'}
                        or any(type(worker[key]) is not str or not Path(worker[key]).is_absolute() for key in ('runLog','bindingRequest'))
                        or any(not isinstance(worker[key], str) or not re.fullmatch('[a-f0-9]{64}',worker[key]) for key in ('runSha256','requestSha256'))):
                    raise ValueError('runtime_session_invalid_worker')
                worker_settings = {**config, **worker}
                worker_reference = bind_worker(worker_settings)
            if sequential:
                checked_context(selection, {'skill': arguments['skill_id'], 'xids': []}, output)
                seen_tool_calls.add(call['call_id'])
                continue_with_context(call['call_id'], tool['name'], output['skill'])
                continue
            if selection:
                checked_context(selection, arguments, output)
            elif not isinstance(output, dict) or set(output) != {'xid','content','contentHash'} or output['xid'] != XID or not isinstance(output['content'],str) or output['contentHash'] != DOCUMENT_HASH or sha(output['content'].encode()) != DOCUMENT_HASH:
                raise ValueError('runtime_tool_result_mismatch')
            previous_bytes = len(encoded) + len(encode(transport.payload))
            body = {**common, 'previous_response_id':outcome['response_id'],
                    'input':[{'type':'function_call_output','call_id':call['call_id'],'output':encode(output).decode()}],
                    'tools':[], 'tool_choice':'none'}
            if session:
                # A separate executor response with its own Core binding and explicit scoped input.
                work_instruction = []
                if work_files is not None:
                    work_instruction = [{'role': 'developer', 'content': (
                        'Inspect the host-provided files. Return only strict JSON with exactly one key '
                        'edits, a nonempty array of {"find":"exact unique old text","replace":"new text"}. '
                        'Each find is at least 12 characters and entirely within the existing keydown '
                        'listener in chatClient. Use literal characters from that source. Do not edit the '
                        'checker. The extension applies and tests the proposal and records verified results. '
                        'Do not claim that a test has run in the response.'
                    )}]
                worker_context = {'selected_skill': output['skill']}
                if workspace_tools:
                    binding = worker_reference.binding
                    snapshot = binding['run_snapshot']['fields']
                    worker_context['verified_execution_binding'] = {
                        'binding_origin': binding['binding_origin'],
                        'run_id': binding['run_id'],
                        'work_item_id': binding['work_item_id'],
                        'scope_in': binding['scope_in'],
                        'scope_out': binding['scope_out'],
                        'responsibility': binding['responsibility'],
                        'executor': snapshot['executor'],
                        'host_execution': (
                            'Core verified this Skill Run and ExecutionBinding before model execution. '
                            'The provided read_workspace_file, apply_workspace_edits, and run_workspace_test '
                            'functions are the bound VS Code execution tools for this work item. '
                            'Their returned results are the observed local evidence.'
                        ),
                    }
                body = {**common,'input':[
                    initial_messages[0],
                    {'role':'developer','content':encode(worker_context).decode()},
                    *work_instruction,
                    *initial_messages[1:],
                    {'role':'user','content':encode({'resolved_xrefkit_documents':output['documents']}).decode()},
                ],'tools':[],'tool_choice':'none'}
                if work_files is not None:
                    body['input'].append({'role': 'user', 'content': encode({'workspace_files': work_files}).decode()})
                if workspace_tools:
                    body.update(tools=workspace_tools, tool_choice='auto', parallel_tool_calls=False)
                    if 'workerMaxOutputTokens' in trial:
                        common = {**common, 'max_output_tokens': trial['workerMaxOutputTokens']}
                        body['max_output_tokens'] = trial['workerMaxOutputTokens']
                previous_bytes = 0
        else:
            if not (workspace_tools or sequential) and any(
                    x.get('type') == 'function_call' for x in transport.payload.get('output', [])):
                raise ValueError('runtime_tool_count_refused')
            if round_index == 1 and not sequential:
                if selection:
                    emit({'type':'runtime.context_sent','requestId':request['requestId'],'callId':call['call_id'],
                          'skill':output['skill']['id'],'skillHash':output['skill']['contentHash'],
                          'documents':[{'xid': doc['xid'], 'sha256':doc['contentHash']} for doc in output['documents']],
                          'bodySha256':sha(encoded),'responseId':outcome['response_id']})
                else:
                    emit({'type':'runtime.tool_sent','requestId':request['requestId'],'callId':call['call_id'],
                          'xid':XID,'contentHash':DOCUMENT_HASH,'responseId':outcome['response_id']})
            if workspace_tools or sequential:
                next_call = workspace_proposal(transport.payload, parse, knowledge=sequential)
                if next_call is not None:
                    call_id, name, arguments = next_call
                    if round_index == rounds - 1:
                        raise ValueError('runtime_context_round_limit' if sequential else 'runtime_workspace_round_limit')
                    if call_id in seen_tool_calls or call_id == call['call_id']:
                        raise ValueError('runtime_tool_correlation')
                    seen_tool_calls.add(call_id)
                    provider_id = outcome['response_id']
                    event_type = 'runtime.workspace_tool'
                    if sequential:
                        xid = arguments['xid']
                        if xid in seen_xids:
                            raise ValueError('runtime_tool_correlation')
                        seen_xids.add(xid)
                        definition = KNOWLEDGE_TOOL
                        event_type = 'runtime.knowledge_tool'
                    else:
                        definition = next(entry for entry in workspace_tools if entry['name'] == name)
                    reply = await_tool({
                        'type':event_type,'requestId':request['requestId'],'executionId':execution,
                        'responseId':provider_id,'callId':call_id,'name':name,'arguments':arguments,
                        'schemaSha256':sha(encode(definition)),
                    })
                    if not round_gate():
                        raise ValueError('runtime_cancelled')
                    if (not isinstance(reply, dict) or set(reply) != {'operation', 'requestId', 'responseId', 'callId', 'output'}
                            or reply['operation'] != 'tool_result' or reply['requestId'] != request['requestId']
                            or reply['responseId'] != provider_id or reply['callId'] != call_id
                            or not isinstance(reply['output'], dict) or reply['output'].get('status') not in ('ok', 'error')):
                        raise ValueError('runtime_tool_correlation')
                    if sequential:
                        value = reply['output']
                        if value.get('xid') != xid:
                            raise ValueError('runtime_tool_result_mismatch')
                        if value['status'] == 'ok':
                            if (set(value) != {'status', 'xid', 'content', 'contentHash'}
                                    or type(value['content']) is not str
                                    or sha(value['content'].encode()) != value['contentHash']):
                                raise ValueError('runtime_tool_result_mismatch')
                        elif (set(value) != {'status', 'xid', 'code'}
                              or type(value['code']) is not str
                              or not re.fullmatch(r'runtime_knowledge_[a-z_]{1,60}', value['code'])):
                            raise ValueError('runtime_tool_result_mismatch')
                        continue_with_context(call_id, name, value)
                        continue
                    tool_output = encode(reply['output'])
                    if len(tool_output) > 60000:
                        raise ValueError('runtime_tool_result_mismatch')
                    previous_bytes += len(encoded) + len(encode(transport.payload))
                    body = {**common, 'previous_response_id':provider_id, 'input':[
                        {'type':'function_call_output','call_id':call_id,'output':tool_output.decode()},
                    ], 'tools':workspace_tools, 'tool_choice':'auto', 'parallel_tool_calls':False}
                    continue
            accepted = []
            def deliver(_session,_request,text):
                result={'requestId':request['requestId'],'mode':'normal','text':text}
                if workspace_tools or sequential:
                    result['responseId'] = outcome['response_id']
                if deliver_result(result):
                    accepted.append(result)
                    return True
                return False
            status=handoff_result(journal,execution,request['sessionId'],request['requestId'],round_gate,deliver)
            if status!='handed_off' or len(accepted)!=1:
                raise ValueError('runtime_result_unavailable')
            return accepted[0]
