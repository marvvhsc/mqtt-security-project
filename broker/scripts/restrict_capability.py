"""Restrict plug commands without disabling the controller's status access.

This is an explicit response experiment, not an automatic attack detector.
Only home_controller / plug_commands is supported. Restore removes our deny
role; it never enables an account or replaces its original permissions.
"""
import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import sys
import uuid

from setup_broker import ACCOUNTS, AdminAPI, COMMAND_TOPIC

USERNAME = 'home_controller'
CAPABILITY = 'plug_commands'
BASE_ROLE = 'plug_controller'
DENY_ROLE = 'response_deny_plug_commands'
DENY_PRIORITY = 100000
DENY_ACL = dict(acltype='publishClientSend', topic=COMMAND_TOPIC, allow=False)


def load_request(args):
    if args.alert:
        if args.action or args.username or args.capability:
            raise ValueError('Use --alert or --action/--username/--capability, not both')
        request = json.loads(args.alert.read_text(encoding='utf-8-sig'))
        if not isinstance(request, dict):
            raise ValueError('Alert must be a JSON object')
    else:
        request = dict(action=args.action, username=args.username,
                       capability=args.capability, reason=args.reason)
    if request.get('action') not in ('restrict', 'restore'):
        raise ValueError('Action must be restrict or restore')
    if request.get('username') != USERNAME or request.get('capability') != CAPABILITY:
        raise ValueError('Only home_controller / plug_commands is supported')
    if not isinstance(request.get('reason', ''), str):
        raise ValueError('Reason must be text')
    return {name: request.get(name, '') for name in ('action', 'username', 'capability', 'reason')}


def acl_signatures(entries):
    if not isinstance(entries, list) or any(not isinstance(a, dict) for a in entries):
        raise ValueError('Invalid broker ACL response')
    if any(type(a.get('allow')) is not bool for a in entries):
        raise ValueError('ACL allow/deny values must be boolean')
    return [(a.get('acltype'), a.get('topic'), a.get('allow')) for a in entries]


def plan_change(action, client_data, base_data, deny_data):
    """Preflight every relevant grant before changing the narrow deny role."""
    if action not in ('restrict', 'restore'):
        raise ValueError('Unsupported action')
    if not client_data or not base_data:
        raise ValueError('Run normal broker provisioning first; account/base role is missing')
    client = client_data['client']
    if client.get('disabled') or client.get('groups'):
        raise ValueError('Controller is disabled or has group grants; review manually')
    roles = client.get('roles', [])
    names = [r['rolename'] for r in roles]
    if BASE_ROLE not in names or set(names) - {BASE_ROLE, DENY_ROLE} or len(names) != len(set(names)):
        raise ValueError('Unexpected controller roles; review manually')
    priorities = {r['rolename']: r.get('priority', -1) for r in roles}
    if any(type(v) is not int for v in priorities.values()) or priorities[BASE_ROLE] >= DENY_PRIORITY:
        raise ValueError('Base role priority could override the command denial')
    expected = ACCOUNTS[-1][2]
    actual = acl_signatures(base_data['role'].get('acls', []))
    if len(actual) != len(expected) or set(actual) != set(acl_signatures(expected)):
        raise ValueError('Base controller permissions differ from the expected policy')
    if deny_data is not None:
        if acl_signatures(deny_data['role'].get('acls', [])) != acl_signatures([DENY_ACL]):
            raise ValueError('Conflicting response deny role; no changes made')
    if DENY_ROLE in names and (deny_data is None or priorities[DENY_ROLE] != DENY_PRIORITY):
        raise ValueError('Existing deny assignment is inconsistent; review manually')
    if action == 'restore':
        return [('removeClientRole', dict(username=USERNAME, rolename=DENY_ROLE))] if DENY_ROLE in names else []
    commands = []
    if deny_data is None:
        commands = [('createRole', dict(rolename=DENY_ROLE)),
                    ('addRoleACL', dict(rolename=DENY_ROLE, **DENY_ACL))]
    if DENY_ROLE not in names:
        commands.append(('addClientRole', dict(username=USERNAME, rolename=DENY_ROLE,
                                               priority=DENY_PRIORITY)))
    return commands


def inspect(api):
    defaults = api.request('getDefaultACLAccess')['acls']
    for kind in ('publishClientSend', 'subscribe'):
        if not any(a.get('acltype') == kind and a.get('allow') is False for a in defaults):
            raise ValueError(f'Default {kind} must be deny')
    return (api.request('getClient', username=USERNAME),
            api.request('getRole', rolename=BASE_ROLE),
            api.request('getRole', rolename=DENY_ROLE, missing_ok=True))


def change_capability(api, action, record):
    before = inspect(api)
    commands = plan_change(action, *before)
    # No account passwords or password hashes are included in the audit.
    record('planned', commands=[dict(command=c, **fields) for c, fields in commands])
    for command, fields in commands:
        record('command_requested', command=command, fields=fields)
        api.request(command, **fields)
        record('command_completed', command=command)
    if plan_change(action, *inspect(api)):
        raise RuntimeError('Post-change role verification failed; inspect broker state')
    status = 'policy_verified' if commands else 'no_change'
    record(status)
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--action', choices=('restrict', 'restore'))
    parser.add_argument('--username')
    parser.add_argument('--capability')
    parser.add_argument('--reason', default='manual capability response experiment')
    parser.add_argument('--alert', type=Path, help='Explicit capability request; generic disable alerts are refused')
    parser.add_argument('--port', type=int, default=1885)
    parser.add_argument('--audit', type=Path, default=Path('.local/capability-response/audit.jsonl'))
    parser.add_argument('--dry-run', action='store_true', help='Validate request only; does not inspect live policy')
    args = parser.parse_args(argv)
    try:
        request = load_request(args)
        if not 1 <= args.port <= 65535:
            raise ValueError('Invalid port')
        if args.dry_run:
            print(f"DRY RUN: {request['action']} {USERNAME} / {CAPABILITY} on 127.0.0.1:{args.port}; no change made.")
            print('Request validation only; live permissions were not inspected.')
            return 0
        password = os.environ.get('MOSQUITTO_ADMIN_PASSWORD') or getpass.getpass('Dynamic Security admin password: ')
        if not password:
            raise ValueError('Admin password cannot be empty')
        args.audit.parent.mkdir(parents=True, exist_ok=True)
        with args.audit.open('a', encoding='utf-8') as audit:
            operation_id = uuid.uuid4().hex

            def record(status, **extra):
                row = dict(timestamp_utc=datetime.now(timezone.utc).isoformat(),
                           operation_id=operation_id, port=args.port, host='127.0.0.1',
                           **request, status=status, **extra)
                audit.write(json.dumps(row, allow_nan=False) + '\n')
                audit.flush()

            api = None
            record('requested')
            try:
                api = AdminAPI(args.port, password)
                status = change_capability(api, request['action'], record)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, KeyboardInterrupt):
                record('not_verified', note='Some commands may have applied. Inspect policy before retrying.')
                raise
            finally:
                if api is not None:
                    api.close()
        print(f"{status}: {request['action']} {USERNAME} / {CAPABILITY}")
        print('Role changes can disconnect the target; reconnect and subscribe again for status access.')
        print('Verify actual command rejection and status delivery with MQTT clients.')
        print(f'Audit: {args.audit}')
        return 0
    except KeyboardInterrupt:
        print('Stopped; inspect audit and broker policy before retrying.', file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, EOFError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
