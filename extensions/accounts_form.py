"""Guided metadata UI over existing panel inputs/options and the existing registry writer.
No credential files, native login/store calls, or invented native references live here.
"""
import hashlib
import json
import re
import unicodedata
from account_credentials import MAX_ACCOUNTS, snapshot, validate, selection_problem, credential_backend
from vqro_ext import VqroError
from vqro_display import label

VIEW = 'accounts-add'
RUNTIMES = {'pi': 'Pi', 'claude': 'Claude', 'codex': 'Codex'}
# Approved existing account routes, not an exhaustive native-provider/auth qualification.
PROVIDERS = {'pi': {'anthropic': 'Anthropic', 'openai-codex': 'OpenAI Codex'},
             'claude': {'anthropic': 'Anthropic'}, 'codex': {'openai': 'OpenAI'}}
ADVANCED_INPUT = 'JSON {id,label,runtime,provider?,kind,native_provider?|login_ref?|secret_ref?,host?}; opaque references, never tokens'


def advanced_row():
    return {'text': 'Advanced: add account metadata JSON…', 'input': ADVANCED_INPUT, 'command': 'accounts.add'}


def account_label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or not value.isprintable():
        raise VqroError('Enter an account name using 1–128 printable characters.', 'invalid')
    return value.strip()


def propose_account(rows, runtime, provider, name, *, login_ref=None, host=None, secret_ref=None):
    """Generate only metadata IDs/aliases; real native/keychain references must already exist."""
    if not isinstance(runtime, str) or runtime not in RUNTIMES:
        raise VqroError('Choose Pi, Claude or Codex.', 'invalid')
    if not isinstance(provider, str) or provider not in PROVIDERS[runtime]:
        raise VqroError('Choose a provider from the list; custom providers use Advanced JSON.', 'invalid')
    name = account_label(name)
    if len(rows) >= MAX_ACCOUNTS:
        raise VqroError('The account list is full. Remove unused metadata before adding another account.', 'overloaded')
    ascii_name = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()
    base = re.sub('[^a-z0-9]+', '-', ascii_name).strip('-')[:59].rstrip('-') or 'account'
    ids = {row.get('id') for row in rows}
    aliases = {row.get('native_provider') for row in rows}
    for number in range(1, 2 * MAX_ACCOUNTS + 3):
        suffix = '' if number == 1 else '-' + str(number)
        ident = base[:59 - len(suffix)].rstrip('-') + suffix
        alias = 'vqro-' + ident
        if ident != 'normal' and ident not in ids and (runtime != 'pi' or alias not in aliases):
            break
    else:
        raise VqroError('Could not find an unused account name. Choose a different label.', 'conflict')
    row = {'id': ident, 'label': name, 'runtime': runtime, 'provider': provider, 'kind': 'subscription'}
    if runtime == 'pi':
        if any(value is not None for value in (login_ref, host, secret_ref)):
            raise VqroError('Pi uses its generated native alias, not another runtime’s reference.', 'invalid')
        row['native_provider'] = alias
    elif runtime == 'codex':
        if host is not None or secret_ref is not None:
            raise VqroError('Choose a native Codex saved login.', 'invalid')
        row['login_ref'] = login_ref
    else:
        if login_ref is not None:
            raise VqroError('Claude needs an existing execution-backend keychain reference.', 'invalid')
        row.update(host=host, secret_ref=secret_ref)
    row = validate(row)
    problem = selection_problem(row)
    if problem:
        raise VqroError(problem, 'invalid')
    return row


def preview_hash(account):
    """Bind every normalized metadata field, not just the generated names."""
    return hashlib.sha256(json.dumps(account, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


class AddAccountForm:
    FIELDS = {'_form', 'runtime', 'provider', 'label', 'host', 'secret_ref', 'value', 'text',
              '_account_revision', '_preview_hash'}

    def __init__(self, ext, register):
        self.ext, self.register = ext, register

    @staticmethod
    def action(stage, state):
        return {'command': 'accounts.add', 'args': {'_form': stage, **state}}

    def handle(self, args):
        if set(args) - self.FIELDS:
            raise VqroError('This form accepts account labels and existing references only, never tokens.', 'invalid')
        self.ext.fresh()
        stage = args.get('_form', 'open')
        state = {key: args[key] for key in ('runtime', 'provider', 'label', 'host', 'secret_ref') if key in args}
        if stage == 'runtime':
            runtime = args.get('value')
            if not isinstance(runtime, str) or runtime not in RUNTIMES:
                raise VqroError('Choose Pi, Claude or Codex.', 'invalid')
            state = {'runtime': runtime, **({'label': account_label(state['label'])} if 'label' in state else {})}
            if len(PROVIDERS[runtime]) == 1:
                state['provider'] = next(iter(PROVIDERS[runtime]))
        elif stage == 'provider':
            runtime, provider = state.get('runtime'), args.get('value')
            if not isinstance(runtime, str) or runtime not in PROVIDERS or not isinstance(provider, str) or provider not in PROVIDERS[runtime]:
                raise VqroError('Choose a provider from the list; custom providers use Advanced JSON.', 'invalid')
            state['provider'] = provider
        elif stage == 'label':
            state['label'] = account_label(args.get('text'))
        elif stage == 'host':
            state['host'] = credential_backend(self.ext, args.get('value'))
            state.pop('secret_ref', None)  # references belong to a backend, never carry one to another host
        elif stage == 'reference':
            reference = args.get('text')
            if not isinstance(reference, str) or not re.fullmatch('[0-9a-f]{32}', reference):
                raise VqroError('Enter the 32-character opaque reference returned by the existing keychain helper, never a token.', 'invalid')
            state['secret_ref'] = reference
        elif stage == 'save':
            return self.save(state, args)
        elif stage != 'open':
            raise VqroError('Reopen Add account to continue.', 'invalid')
        if 'label' in state:
            state['label'] = account_label(state['label'])
        if state.get('runtime') != 'claude' and any(key in state for key in ('host', 'secret_ref')):
            raise VqroError('Credential references must belong to the selected runtime.', 'invalid')
        if 'secret_ref' in state and (not isinstance(state['secret_ref'], str) or not re.fullmatch('[0-9a-f]{32}', state['secret_ref'])):
            raise VqroError('Enter only an existing 32-character opaque keychain reference, never a token.', 'invalid')
        return self.render(state)

    def proposal(self, rows, state):
        if state.get('runtime') == 'claude':
            credential_backend(self.ext, state.get('host'))
        return propose_account(rows, state.get('runtime'), state.get('provider'), state.get('label'),
                               host=state.get('host'), secret_ref=state.get('secret_ref'))

    def save(self, state, args):
        if state.get('runtime') == 'codex':
            raise VqroError('Choose a real Codex login from the saved-logins picker.', 'invalid')
        rows, revision = snapshot(self.ext)
        if type(args.get('_account_revision')) is not int or args['_account_revision'] != revision:
            raise VqroError('Account changed since preview; preview again.', 'stale')
        account = self.proposal(rows, state)
        if preview_hash(account) != args.get('_preview_hash'):
            raise VqroError('Account changed since preview; preview again.', 'stale')
        # Same canonical writer and CAS. No native action follows this transaction.
        return self.register(account, expected=revision)

    def render(self, state):
        rows, revision = snapshot(self.ext)
        runtime = state.get('runtime')
        if runtime is not None and (not isinstance(runtime, str) or runtime not in RUNTIMES):
            raise VqroError('Choose Pi, Claude or Codex.', 'invalid')
        items = [{'type': 'text', 'text': 'Add labels and existing credential references only. This does not sign in or change running agents.'},
                 {'type': 'select', 'text': 'Runtime' if runtime else 'Runtime (choose…)', 'value': runtime,
                  'options': [{'label': title, 'value': key} for key, title in RUNTIMES.items()],
                  **self.action('runtime', {'label': state['label']} if 'label' in state else {})}]
        if runtime == 'codex':
            items += [{'type': 'text', 'text': 'Provider: OpenAI · Kind: subscription (from native saved login)'},
                      {'text': 'Choose a saved Codex login…', 'command': 'accounts.codex.logins', 'args': {'_guided': True}},
                      {'type': 'text', 'style': 'dim', 'text': 'Choose the existing managed setup and native login, then enter a label. If none exists, use Accounts → Sign in… and refresh saved logins.'}]
        elif runtime is not None:
            provider = state.get('provider')
            if provider is not None and (not isinstance(provider, str) or provider not in PROVIDERS[runtime]):
                raise VqroError('Choose a supported provider from the list.', 'invalid')
            if runtime == 'pi':
                items.append({'type': 'select', 'text': 'Provider' if provider else 'Provider (choose…)', 'value': provider,
                              'options': [{'label': title, 'value': key} for key, title in PROVIDERS[runtime].items()],
                              **self.action('provider', state)})
            else:
                items.append({'type': 'text', 'text': 'Provider: Anthropic · Kind: subscription (existing keychain reference)'})
            items.append({'text': 'Label: ' + state.get('label', 'enter a name…'),
                          'input': 'Account label (1–128 printable characters; not credentials)',
                          'prefill': state.get('label', ''), **self.action('label', state)})
            if runtime == 'claude':
                hosts = [{'label': label(value.get('name') or key) + ' · ' + label(key), 'value': key}
                         for key, value in sorted(self.ext.providers.items())
                         if isinstance(key, str) and isinstance(value, dict) and value.get('role') == 'backend' and value.get('state') == 'connected']
                if hosts:
                    items.append({'type': 'select', 'text': 'Execution backend' if state.get('host') else 'Execution backend (choose…)', 'value': state.get('host'), 'options': hosts,
                                  **self.action('host', state)})
                else:
                    items.append({'type': 'text', 'style': 'warn', 'text': 'No connected execution backend. Connect one first; Accounts → Sign in… is available for native shared login.'})
                items.append({'type': 'text', 'style': 'dim', 'text': 'Use an existing subscription keychain reference from the private helper. Native shared sign-in does not create that reference; never paste a token here.'})
                if state.get('host'):
                    credential_backend(self.ext, state['host'])
                    items.append({'text': 'Existing opaque keychain reference' + (': provided' if state.get('secret_ref') else ': enter reference…'),
                                  'input': 'Existing opaque reference (32 hex characters, never a token)',
                                  'prefill': state.get('secret_ref', ''), **self.action('reference', state)})
            complete = bool(state.get('label') and provider and (runtime == 'pi' or state.get('host') and state.get('secret_ref')))
            if complete:
                account = self.proposal(rows, state)
                items += [{'type': 'text', 'text': 'Generated id: ' + account['id']},
                          *([{'type': 'text', 'text': 'Generated native alias: ' + account['native_provider']}] if runtime == 'pi' else []),
                          {'type': 'text', 'style': 'dim', 'text': 'Kind: subscription. Metadata only; login and quota have not been verified.'},
                          {'text': 'Save account metadata', **self.action('save', dict(state, _account_revision=revision,
                              _preview_hash=preview_hash(account)))}]
        items += [advanced_row(), {'text': 'Accounts → Sign in…', 'command': 'accounts.show'}]
        self.ext.publish(VIEW, {'title': 'Add account', 'requires': ['menu', 'input'], 'items': items})
        return {'client': {'popup': {'view': VIEW, 'width': 92}}}
