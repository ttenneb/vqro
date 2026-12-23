"""Positive, bounded lifetime proof. Fixed SDK facts, never effect/parent authority."""
import copy

TEXT_LIMIT = 4096


def resource_observation(row):
    if not isinstance(row,dict) or any(not isinstance(row.get(key),str) or not row[key]
            or len(row[key])>TEXT_LIMIT for key in ('id','kind','incarnation','provider','instance')):
        return {'unknown':True}
    try:
        native = (row.get('data') or {}).get('agent') or {}
        fact = {key:row.get(key) for key in ('id','kind','host','incarnation','provider','instance','backend_ref','principal')}
        fact.update(generation=row.get('provider_generation'),epoch=native.get('epoch'),
                    session=(native.get('session') or {}).get('id'),native_principal=native.get('principal'),
                    tool_principal=native.get('tool_principal'),available=row.get('available'),state=row.get('state'),
                    lifecycle=native.get('lifecycle') if row.get('kind')=='agent' else None)
        for key,value in fact.items():
            if value is None: continue
            if isinstance(value,str) and len(value)<=TEXT_LIMIT: continue
            if key=='generation' and type(value) is int and value>=0: continue
            if key=='available' and type(value) is bool: continue
            return {'unknown':True}
        return {'resource':fact}
    except (AttributeError,TypeError): return {'unknown':True}


def live(fact):
    if not fact or fact['available'] is not True or fact['state']!='live': return False
    if fact['kind'] not in ('agent','terminal'): return False
    if any(not isinstance(fact[key],str) or not fact[key] for key in ('id','incarnation','provider','instance')): return False
    return fact['kind']=='terminal' or (fact['lifecycle']=='live' and type(fact['generation']) is int
        and fact['generation']>=0 and all(isinstance(fact[key],str) and fact[key] for key in ('epoch','session')))


def reservation_baseline(ext, prepared):
    """Only the prepared parent/current host; immutable data in the reservation."""
    if not isinstance(prepared,dict): return None
    try:
        from agent_notice_repair import binding,pin
        with ext.cache_lock:
            if ext.degraded or ext.__dict__.get('_snapshot_replacing',False): return None
            parent = prepared['parent']
            if binding(ext.resources,parent['id'])!=parent or pin(ext.resources,parent,ext.epoch)!=prepared['pin']: return None
            rows = [ext.resources[parent['id']]]
            if parent.get('host'): rows.append(ext.resources[parent['host']['id']])
            facts = [resource_observation(row).get('resource') for row in rows]
            if not all(live(fact) for fact in facts): return None
            return tuple(tuple(fact.items()) for fact in facts)
    except (AttributeError,KeyError,TypeError,ValueError): return None


def birth_marker(manager,origin):
    """Existing Core effect event: producer epoch/global seq, NOT callback time."""
    retained = manager.notice_spawn_markers.get(origin['spawn']['effect'])
    if retained is False: return False
    marker = origin.get('birth_marker') or retained
    if marker is None: return None
    if (not isinstance(marker,dict) or marker.get('epoch')!=origin['core_epoch']
            or type(marker.get('seq')) is not int or marker['seq']<0): return False
    if getattr(manager.ext,'seq',-1)<marker['seq']: return None
    origin['birth_marker'] = dict(marker)
    origin['birth_cut'] = marker['seq']  # diagnostic only; explicitly Core-ordered
    return marker


def birth_stamp(origin, history, current):
    """Core::record_spawn's ONE terminal None -> managed principal stamp.

    Only pre-reply live facts of this exact returned terminal can normalize.
    Every other fact must be identical; the raw journal is never rewritten.
    """
    principal = origin.get('birth_principal')
    host = origin['spawn']['host']['id']
    rows = []
    for _callback_serial,row in history:
        if row.get('resource',{}).get('id')!=host: continue
        if row.get('core_epoch')!=origin['birth_marker']['epoch'] or type(row.get('core_seq')) is not int: return False
        rows.append((row['core_seq'],row['resource']))
    if not isinstance(principal,str) or principal in ('','undeclared','owner-unset'):
        return [row for _,row in history]  # no exception without an actual known Core stamp
    canonical = next((fact for _,fact in rows if fact['principal']==principal),current.get(host))
    if canonical is None: return [row for _,row in history]
    if canonical['kind']!='terminal' or canonical['principal']!=principal: return False
    normalized = []; known = False; unstamped = False; stamp_in_birth = False
    for producer_seq,fact in rows:
        if any(value!=canonical[key] for key,value in fact.items() if key!='principal'): return False
        if fact['principal'] is None:
            if known or producer_seq>=origin['birth_marker']['seq']: return False
            unstamped = True
        elif fact['principal']==principal:
            known = True
            stamp_in_birth |= producer_seq<origin['birth_marker']['seq']
        else: return False
    if unstamped and not stamp_in_birth: return False
    for _,row in history:
        fact = row.get('resource')
        if fact is not None and fact['id']==host and fact['principal'] is None:
            row = {'resource':dict(fact,principal=principal)}
        normalized.append(row)
    return normalized


def prove(manager, origin):
    """True=complete proof; None=not-yet-observed birth; False=permanent break.

    Caller holds changed then cache_lock. Every retained fact after reservation
    is checked, also for archived origins. IDs are selected BEFORE the fold, so
    a removal before the first positive child observation cannot be forgotten.
    """
    if origin['ticket_serial']<manager.notice_observation_floor: return False
    marker = birth_marker(manager,origin)
    if marker is None: return None  # queued pre-reply notes have not reached the producer marker yet
    if marker is False: return False
    raw_history = [(serial,row) for serial,row in manager.notice_observations if serial>origin['ticket_serial']]
    resources = manager.ext.resources
    host = origin['spawn']['host']['id']
    host_current = {host:resource_observation(resources.get(host)).get('resource')}
    history = birth_stamp(origin,raw_history,host_current)
    if history is False: return False
    events = [row['resource'] for row in history if 'resource' in row]
    candidates = {fact['id'] for fact in events if fact['kind']=='agent' and fact['host']==host}
    candidates.update(rid for rid,row in resources.items() if row.get('kind')=='agent' and row.get('host')==host)
    if origin.get('child'): candidates.add(origin['child']['id'])
    if len(candidates)>1: return False
    child = next(iter(candidates),None)
    expected = {fact['id']:dict(fact) for fact in origin['baseline']}
    current = {rid:resource_observation(resources.get(rid)).get('resource') for rid in set(expected)|{host}|candidates}
    # Verified local spawn is the only permitted terminal birth. Pin its full
    # first facts, checking structural identity against the actual effect reply.
    host_events = [fact for fact in events if fact['id']==host]
    host_fact = origin.get('host_fact') or (host_events[0] if host_events else current.get(host))
    if host_fact:
        if any(host_fact.get(key)!=value for key,value in origin['spawn']['host'].items()): return False
        expected[host] = host_fact
    if child:
        child_events = [fact for fact in events if fact['id']==child]
        child_fact = origin.get('child_fact') or (child_events[0] if child_events else current.get(child))
        if not child_fact or child_fact['kind']!='agent' or child_fact['host']!=host: return False
        expected[child] = child_fact
        origin['first_seen'] = copy.deepcopy(child_fact)  # reporting, NOT authority
    watched = set(expected) | {host} | ({child} if child else set())
    # No departure is permitted, even before first publication or after archive.
    if any(row.get('unknown') or row.get('removed') in watched for row in history): return False
    if not all(live(fact) for fact in expected.values()): return False
    for fact in events:
        if fact['id'] in watched and fact!=expected.get(fact['id']): return False
        if fact['kind']=='agent' and fact['host']==host and fact['id']!=child: return False
    for rid,fact in expected.items():
        if current.get(rid)!=fact: return False
    if not host_fact or not child: return None
    # A complete positive certificate is immutable; later facts must equal it.
    origin.setdefault('host_fact',copy.deepcopy(host_fact))
    origin.setdefault('child_fact',copy.deepcopy(expected[child]))
    return True
