"""Server-owned Workspace tool policy, CLI risk classification, and exact expiring approval receipts."""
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

# High-risk mutating CLI subcommands that send external communications,
# permanently destroy data, or widen sharing permissions.
HIGH_RISK_CLI_MUTATIONS: dict[str, dict[str, str]] = {
    'gmail': {
        'send': 'Sends an external email immediately as your Google account.',
        'send-with-attachment': 'Sends an external email with file attachment(s) as your Google account.',
        'reply': 'Sends an email reply immediately as your Google account.',
        'forward': 'Forwards an email to another recipient as your Google account.',
        'send-draft': 'Sends an existing draft immediately as your Google account.',
        'trash': 'Moves Gmail message(s) to Trash.',
        'delete-draft': 'Permanently deletes a Gmail draft (bypasses Trash and cannot be undone).',
        'delete-label': 'Permanently deletes a Gmail label.',
    },
    'gdrive': {
        'empty-trash': 'Permanently deletes EVERY file in Google Drive Trash. This cannot be undone.',
        'trash': 'Moves a Google Drive file or folder to Trash.',
        'share': 'Grants external access to a Google Drive file or folder.',
        'remove-permission': 'Revokes someone else\'s access to a Google Drive file or folder.',
    },
    'gdocs': {
        'delete-doc': 'Permanently deletes the entire Google Doc. This cannot be undone.',
        'delete': 'Permanently deletes a content range from the Google Doc.',
        'clear': 'Clears all content in the Google Doc.',
        'delete-tab': 'Permanently deletes a tab from the Google Doc.',
        'delete-comment': 'Permanently deletes a comment thread from the Google Doc.',
        'share': 'Grants external access to the Google Doc.',
    },
    'gsheets': {
        'delete': 'Permanently deletes the entire Google Spreadsheet. This cannot be undone.',
        'delete-sheet': 'Permanently deletes a sheet tab and all its data.',
        'delete-rows': 'Permanently deletes rows from the spreadsheet.',
        'delete-cols': 'Permanently deletes columns from the spreadsheet.',
        'clear': 'Clears cell values from the target range.',
        'share': 'Grants external access to the Google Spreadsheet.',
    },
    'gslides': {
        'delete-slide': 'Permanently deletes a slide and its speaker notes.',
        'delete-element': 'Permanently deletes an element from a slide.',
        'share': 'Grants external access to the Google Slides presentation.',
    },
}

UNATTENDED_BLOCKED_GMAIL_COMMANDS = frozenset({
    'send', 'send-with-attachment', 'reply', 'forward', 'react', 'create-reaction', 'send-draft',
})


def tool_policy(service: str, name: str) -> str:
    if name in READ_TOOLS.get(service, ()):
        return 'read'
    if name in PREVIEW_TOOLS.get(service, ()):
        return 'preview'
    if name in CONFIRM_TOOLS.get(service, ()):
        return 'confirm'
    return 'blocked'


def cli_tool_policy(cli: str, namespace: str, command: str) -> str:
    """Return 'read', 'confirm', or 'blocked' for a Google Workspace CLI invocation."""
    from weai.agent_runtime.google_cli_broker import ALLOWED_SUBCOMMANDS

    allowed = ALLOWED_SUBCOMMANDS.get(cli, {}).get(namespace, frozenset())
    if command not in allowed:
        return 'blocked'
    if namespace == 'readonly':
        return 'read'
    if namespace == 'mutate':
        return 'confirm'
    return 'blocked'


def cli_risk_assessment(cli: str, namespace: str, command: str, args: list[str] | None = None) -> tuple[str, str | None]:
    """Classify a CLI mutation into ('high' | 'standard' | 'read', warning_message)."""
    if namespace == 'readonly':
        return 'read', None
    high_map = HIGH_RISK_CLI_MUTATIONS.get(cli, {})
    warning = high_map.get(command)
    if warning:
        if command == 'share' and args and any(
            arg == 'anyone' or arg == '--type=anyone' for arg in args
        ):
            warning = 'Creates a PUBLIC share link accessible to anyone on the internet.'
        return 'high', warning
    return 'standard', None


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
