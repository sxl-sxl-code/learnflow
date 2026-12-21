"""Bound follow-up context without limiting how many questions a user can ask."""
import json


def recent_history(state, *, max_turns=5, max_bytes=64000):
    messages = state['messages']
    starts = [i for i, message in enumerate(messages) if message['role'] == 'user']
    history = []
    end = len(messages)
    for start in reversed(starts[-max_turns:]):
        turn = messages[start:end]
        size = len(json.dumps(turn, ensure_ascii=False).encode())
        if size > max_bytes:
            if not history:
                # A long PDF can fill the window alone. Keep the exchange for
                # follow-ups, but require a fresh lookup to cite the paper.
                exchange = [turn[0], {'role': 'assistant', 'content': state['final']['answer']}]
                if len(json.dumps(exchange, ensure_ascii=False).encode()) <= max_bytes:
                    history = exchange
            break
        history = turn + history
        max_bytes -= size
        end = start

    # Carry only evidence still present in successful tool observations. MCP
    # records must pass the same owner and tool checks on every follow-up.
    retained = set()
    remote = []
    for message in history:
        if message['role'] != 'tool':
            continue
        observation = json.loads(message['content'])
        if observation['status'] != 'success':
            continue
        for row in observation['results']:
            ref = row['evidence_id']
            retained.add(ref)
            if ref.startswith('mcp:'):
                remote.append(dict(status='success', tool=row['tool_name'], results=[row]))
    return history, [ref for ref in state.get('evidence', []) if ref in retained], remote
