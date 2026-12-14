"""Project terminal usage only after Runtime has settled the matching receipt."""


def receipt_usage(outcome, payload):
    status = outcome.get('provider_status')
    if (status not in {'completed', 'failed', 'incomplete', 'cancelled'}
            or not isinstance(payload, dict)
            or not outcome.get('response_id')
            or payload.get('id') != outcome['response_id']
            or payload.get('status') != status):
        return {}
    usage = payload.get('usage')
    if not isinstance(usage, dict):
        return {}
    input_tokens, output_tokens = usage.get('input_tokens'), usage.get('output_tokens')
    cost = outcome.get('cost_microusd')
    if any(type(value) is not int or not 0 <= value <= 2**53-1
           for value in (input_tokens, output_tokens, cost)):
        return {}
    # A cancelled response can settle zero with no verified billable usage.
    if status == 'cancelled' and cost == 0 and (input_tokens or output_tokens):
        return {}
    return {'usage': {'inputTokens': input_tokens, 'outputTokens': output_tokens,
                      'costMicrousd': cost}}


def emit_provider_pending(emit, request, execution, outcome, round_index=0):
    response_id, status = outcome.get('response_id'), outcome.get('provider_status')
    if response_id and status in {'queued', 'in_progress'}:
        emit({'type': 'runtime.provider_pending', 'requestId': request['requestId'],
              'executionId': execution, 'responseId': response_id, 'providerStatus': status,
              'round': round_index})
