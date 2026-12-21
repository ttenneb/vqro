"""Model settings from existing declarations, never catalogue/auth discovery."""
from account_credentials import SETTINGS as ACCOUNT_SETTINGS, snapshot, selection_problem, credential_identity
from vqro_display import label
from vqro_ext import VqroError


def is_model(entry):
    return entry.get('type') == 'select' and (entry.get('id') == 'model' or entry.get('category') == 'model')


def restricted(entry, choice):
    # A positive adapter declaration, not a provider/model-name heuristic.
    return choice.get('status', entry.get('choice_status')) == 'not_usable_with_account'


def native_facts(resource):
    data = resource.get('data')
    native = data.get('agent') if isinstance(data, dict) else None
    return native if isinstance(native, dict) else {}


def catalogue_unreported(resource):
    native = native_facts(resource)
    declared = native.get('config')
    return type(native.get('v')) is int and native['v'] == 0 and isinstance(declared, list) and not any(
        is_model(row) for row in declared if isinstance(row, dict))


def reference_summary(ext, resource):
    """Metadata-only equality, not identity, alternatives, capacity or entitlement."""
    published = native_facts(resource).get('account') or {}
    if not isinstance(published, dict) or not published.get('id'):
        return 'Account references unreported'
    try:
        accounts, _revision = snapshot(ext)
        current = next((row for row in accounts if row['id'] == published['id'] and selection_problem(row) is None), None)
        if current is None or any(published.get(key) is not None and published[key] != current.get(key)
                                  for key in ('runtime', 'provider', 'kind', 'native_provider')):
            return 'Account references unreported'
        identity = credential_identity(current)
        if identity is None:
            return 'Account references unreported'
        identities = set()
        for row in accounts:
            if selection_problem(row) is not None:
                continue
            known = credential_identity(row)
            if known is not None and known[:4] == identity[:4]:
                identities.add(known)
        count = len(identities)
        return str(count) + ' configured credential reference' + ('' if count == 1 else 's') + '; access unreported'
    except VqroError:
        return 'Account references unreported'


def model_rows(ext, resource, entry):
    result, groups = [], {}
    choices = [row for row in entry.get('choices') or [] if isinstance(row, dict)]
    current = entry.get('value')
    current_choice = next((row for row in choices if row.get('value') == current), None)
    current_label = entry.get('value_label') or (current_choice or {}).get('label')
    if current is not None and current_label and (current_choice is None or restricted(entry, current_choice)):
        result.append({'type':'text','style':'dim','wrap':True,
                       'text':label(entry.get('label') or entry['id'],80) + ': ' + label(current_label,220)
                              + ' (current, not offered as a switch in this list)'})
    for choice in choices:
        group = choice.get('group') if isinstance(choice.get('group'),str) else ''
        options, badges = groups.setdefault(group, ([], []))
        name = label(str(choice.get('label') or choice.get('value')),120)
        if restricted(entry, choice):
            badges.append({'type':'text','style':'dim','wrap':True,'text':name + ' — Needs another account'})
            continue
        status = choice.get('status',entry.get('choice_status'))
        condition = ('Next turn' if entry.get('applies_from') == 'next_turn' else
                     'Can select' if status == 'switchable_now' else 'Access unreported')
        options.append({'label':name + ' — ' + condition,'value':choice.get('value')})
    for group, (options, badges) in groups.items():
        title = label(entry.get('label') or entry['id'],80) + (' · ' + label(group,80) if group else '')
        if options:
            result.append({'type':'select','text':title,
                'value':current if any(row['value'] == current for row in options) else None,
                'options':options,'command':'agents.configure',
                'args':{'resource':resource['id'],'id':entry['id'],**({'rev':entry['rev']} if 'rev' in entry else {})}})
        elif group:
            result.append({'type':'header','text':title,'style':'heading'})
        result.extend(badges)
    if not groups:
        result.append({'type':'text','text':'Access unreported','style':'dim'})
    omitted = entry.get('omitted_choices')
    if type(omitted) is int and omitted > 0:
        result.append({'type':'text','text':str(omitted)+' models not shown','style':'dim'})
    details = []
    if entry.get('description'):
        details.append({'type':'text','text':label(entry['description'],1000),'style':'dim','wrap':True})
    details.append({'type':'text','text':reference_summary(ext,resource),'style':'dim','wrap':True})
    result.append({'id':'model-settings-details-'+entry['id'],'text':'Details','expanded':False,'children':details})
    return result
