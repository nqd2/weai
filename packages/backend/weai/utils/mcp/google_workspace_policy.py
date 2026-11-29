"""Server-owned Workspace tool policy and exact, expiring approval receipts."""
from __future__ import annotations

import hashlib
import hmac
import json
import time

READ_TOOLS = {
    'drive': frozenset({'download_file_content', 'get_file_metadata', 'get_file_permissions',
                        'get_shared_drive_metadata', 'list_file_revisions', 'list_recent_files',
                        'list_shared_drives', 'read_file_content', 'search_files'}),
    'docs': frozenset({'read_doc'}),
    'sheets': frozenset({'get_spreadsheet', 'get_values'}),
    'slides': frozenset({'read_presentation', 'read_slide_page', 'read_slide_page_thumbnail'}),
}
PREVIEW_TOOLS = {
    'docs': frozenset({'update_doc'}),
    'sheets': frozenset({'update_spreadsheet', 'update_values', 'append_values', 'clear_values', 'batch_update_values', 'batch_clear_values'}),
    'slides': frozenset({'update_presentation'}),
}
CONFIRM_TOOLS = {'drive': frozenset({'copy_file', 'create_file', 'request_access', 'trash_file', 'update_file'})}


def tool_policy(service: str, name: str) -> str:
    if name in READ_TOOLS.get(service, ()):
        return 'read'
    if name in PREVIEW_TOOLS.get(service, ()):
        return 'preview'
    if name in CONFIRM_TOOLS.get(service, ()):
        return 'confirm'
    return 'blocked'


def _key() -> bytes:
    from weai.env import WEAI_SECRET_KEY
    if not WEAI_SECRET_KEY:
        raise ValueError('Workspace tool approval requires the server signing key')
    return WEAI_SECRET_KEY.encode()


def _payload(user_id, chat_id, message_id, call, expires, purpose='workspace-tool-approval-v1'):
    args = call.get('arguments', '{}')
    if isinstance(args, str):
        args = json.loads(args)
    return json.dumps({'purpose': purpose, 'user': user_id, 'chat': chat_id,
                       'message': message_id, 'call': call.get('call_id') or call.get('id'),
                       'tool': call.get('name'), 'arguments': args, 'target': call.get('workspace_target'), 'expires': expires},
                      sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def issue_approval(user_id, chat_id, message_id, call, *, now=None, _purpose='workspace-tool-approval-v1'):
    expires = int(time.time() if now is None else now) + 900
    signature = hmac.new(_key(), _payload(user_id, chat_id, message_id, call, expires, _purpose), hashlib.sha256).hexdigest()
    return {'expires_at': expires, 'signature': signature}


def valid_approval(user_id, chat_id, message_id, call, *, now=None, _purpose='workspace-tool-approval-v1', _field='workspace_approval'):
    try:
        receipt = call[_field]
        expires = receipt['expires_at']
        current = time.time() if now is None else now
        if not user_id or type(expires) is not int or not current < expires <= current + 900:
            return False
        expected = hmac.new(_key(), _payload(user_id, chat_id, message_id, call, expires, _purpose), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, receipt['signature'])
    except (KeyError, TypeError, ValueError):
        return False


def issue_proposal(user_id, chat_id, message_id, call):
    return issue_approval(user_id, chat_id, message_id, call, _purpose='workspace-tool-proposal-v1')


def valid_proposal(user_id, chat_id, message_id, call):
    return valid_approval(user_id, chat_id, message_id, call,
                          _purpose='workspace-tool-proposal-v1', _field='workspace_proposal')
