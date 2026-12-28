//! Two-phase resource bookkeeping. Candidate maps are private to the ordered writer;
//! only independent disappearance fences and pending admission change before replacement.
use super::*;
use crate::{bridge_tokens::Tokens, identity_commit::Finish, rpc::RpcResult};

fn noop() -> Finish {
    Box::new(|_, _| Ok(json!({})))
}
fn expire(tokens: &mut Tokens, ids: &[String]) -> Result<(), RpcError> {
    tokens.expire_hosts(&ids.iter().map(String::as_str).collect())
}
pub(super) struct Registration {
    source: u64,
    generation: u64,
    health: watch::Receiver<provider::Health>,
}

impl Core {
    pub(crate) fn stage_pending_identities(
        &mut self,
        map: &mut IdentityMap,
        tokens: &mut Tokens,
    ) -> Vec<Finish> {
        let pending = self
            .pending_facts
            .iter()
            .filter_map(|(name, rows)| {
                let p = self.providers.get(name)?;
                if !p.synced || !p.health.borrow().connected {
                    return None;
                }
                let instance = &p.info.as_ref()?.instance;
                Some((
                    name.clone(),
                    rows.values()
                        .filter(|(i, _)| i == instance)
                        .map(|(_, facts)| facts.clone())
                        .collect::<Vec<_>>(),
                ))
            })
            .filter(|(_, facts)| !facts.is_empty())
            .collect::<Vec<_>>();
        pending
            .into_iter()
            .filter_map(|(name, facts)| self.stage_upsert(map, tokens, name, facts, false).ok())
            .collect()
    }
    pub(crate) fn stage_upsert(
        &mut self,
        map: &mut IdentityMap,
        tokens: &mut Tokens,
        name: String,
        facts: Vec<ResourceFacts>,
        authoritative: bool,
    ) -> Result<Finish, RpcError> {
        let work = self.prepare_upsert(map, &name, facts, authoritative)?;
        let update = if authoritative {
            map.sync_provider(&name, &work.identities)
        } else {
            map.identify_many(&work.identities)
        }?;
        expire(tokens, &update.replaced)?;
        expire(tokens, &update.removed)?;
        Ok(Box::new(move |c, outcome| {
            let result = outcome.identities.clone().map(|uncertain| {
                let mut update = update;
                update.uncertain = uncertain;
                update
            });
            c.finish_upsert(work, result, false).map(|ids| json!(ids))
        }))
    }

    pub(super) fn prepare_identity_registration(
        &mut self,
        name: &str,
        info: &provider::ProviderInfo,
    ) -> Result<Registration, RpcError> {
        let capabilities = &self.providers[name].handle.capabilities;
        if crate::limits::json_depth(&info.software, crate::limits::JSON_DEPTH).is_err()
            || info.connection == 0
            || info.instance.is_empty()
            || info.instance.len() > 256
            || crate::resource_admission::encoded_bytes(
                &json!({"name":name,"instance":info.instance,"software":info.software,"capabilities":capabilities}),
            ) > 128 * 1024
            || !matches!(info.role.as_str(), "backend" | "runtime")
            || !info.software["name"].is_string()
            || !info.software["version"].is_string()
            || !capabilities
                .as_object()
                .is_some_and(|caps| caps.values().all(Value::is_object))
        {
            return Err(RpcError::invalid(
                "provider supplied invalid registration facts or capabilities",
            ));
        }
        self.charge_provider_registration(name, info)?;
        self.mark_unavailable(name);
        let generation = self.next_provider_source;
        self.next_provider_source += 1;
        self.providers.get_mut(name).unwrap().generation = generation - 1;
        let health = self
            .providers
            .get_mut(name)
            .unwrap()
            .prepare_registration(info.clone());
        let registration = Registration {
            source: self.providers[name].source,
            generation: self.providers[name].generation,
            health,
        };
        if let Some(pending) = self.pending_facts.get_mut(name) {
            pending.retain(|_, (instance, _)| instance == &info.instance);
        }
        self.refresh_pending_admission();
        Ok(registration)
    }

    pub(super) fn finish_identity_registration(
        &mut self,
        name: &str,
        registration: Registration,
        adopted: bool,
    ) {
        let current = self.providers.get(name).is_some_and(|p| {
            p.source == registration.source && p.generation == registration.generation
        });
        if !current {
            return;
        }
        let owner_live = !self.shutdown.is_requested()
            && self.providers[name]
                .owner
                .as_ref()
                .is_none_or(|owner| crate::ext::owner_valid(self, owner));
        let provider = self.providers.get_mut(name).unwrap();
        if !adopted || !owner_live || !provider.publish_registration(&registration.health) {
            provider.fail_registration(&registration.health);
            return;
        }
        let mut diagnostic = crate::event_log::Event::new(crate::event_log::Kind::ProviderConnect)
            .id(crate::event_log::Id::Provider, name)
            .outcome("connected");
        diagnostic.provider_generation = Some(registration.generation);
        self.recorder.offer(diagnostic, "core", "system");
    }

    pub(crate) fn stage_adapter_event(
        &mut self,
        map: &mut IdentityMap,
        tokens: &mut Tokens,
        name: String,
        event: AdapterEvent,
    ) -> Result<Finish, RpcError> {
        if self.shutdown.is_stopped() || !self.providers.contains_key(&name) {
            return Ok(noop());
        }
        let event = match event {
            AdapterEvent::Connected(true, _) => match self.providers[&name].info.clone() {
                Some(info) => AdapterEvent::Registered(info),
                None => return Ok(noop()),
            },
            event => event,
        };
        match event {
            AdapterEvent::Consumed(ack) => Ok(Box::new(move |_, _| {
                let _ = ack.send(());
                Ok(json!({}))
            })),
            AdapterEvent::Snapshot(facts) => self.stage_upsert(map, tokens, name, facts, true),
            AdapterEvent::Upsert(facts) => self.stage_upsert(map, tokens, name, vec![facts], false),
            AdapterEvent::Registered(info) => {
                let registration = match self.prepare_identity_registration(&name, &info) {
                    Ok(registration) => registration,
                    Err(error) => {
                        self.on_adapter_event(
                            &name,
                            AdapterEvent::Connected(false, Some(error.message.clone())),
                        );
                        return Err(error);
                    }
                };
                let ids =
                    match map
                        .retire_provider_except(&name, &info.instance)
                        .and_then(|(ids, _)| {
                            expire(tokens, &ids)?;
                            Ok(ids)
                        }) {
                        Ok(ids) => ids,
                        Err(error) => {
                            self.finish_identity_registration(&name, registration, false);
                            return Err(error);
                        }
                    };
                Ok(Box::new(move |c, outcome| {
                    c.finish_identity_registration(&name, registration, outcome.adopted());
                    if outcome.adopted() {
                        c.retire_visible_adopted(ids, "replaced", None);
                    }
                    if let Err(error) = outcome.identity_result() {
                        c.identity_error(&name, error);
                    }
                    if c.providers.contains_key(&name) {
                        c.provider_event(&name);
                    }
                    Ok(json!({}))
                }))
            }
            AdapterEvent::Removed {
                reference,
                incarnation,
                reason,
            } => {
                self.creations.observe(&name, &reference, None);
                let Some(info) = self.providers[&name].info.clone() else {
                    return Ok(noop());
                };
                let id = map.reference_id(&name, &reference).map(String::from);
                let mut fenced = None;
                if let Some(resource) = id
                    .as_ref()
                    .and_then(|id| self.resources.get_mut(id))
                    .filter(|r| {
                        r.instance == info.instance
                            && r.facts.incarnation == incarnation
                            && r.available
                    })
                {
                    resource.available = false;
                    resource.life.send_replace(false);
                    fenced = Some(resource.to_json());
                }
                if let Some(event) = fenced {
                    self.emit("resource", event);
                }
                if let Some(pending) = self.pending_facts.get_mut(&name) {
                    if pending.get(&reference).is_some_and(|(instance, facts)| {
                        instance == &info.instance && facts.incarnation == incarnation
                    }) {
                        pending.remove(&reference);
                        self.admission.remove_pending(&name, &reference);
                    }
                }
                let (ids, _) = map.retire(|i| {
                    i.provider == name
                        && i.instance == info.instance
                        && i.reference == reference
                        && i.incarnation == incarnation
                })?;
                expire(tokens, &ids)?;
                Ok(Box::new(move |c, outcome| {
                    if outcome.adopted() {
                        c.retire_visible_adopted(ids, "closed", Some((&name, reason)));
                    }
                    let status = outcome
                        .identity_result()
                        .map_err(|error| c.identity_error(&name, error));
                    c.reap_runtime_provider(&name);
                    status?;
                    outcome.tokens.clone()?;
                    Ok(json!({}))
                }))
            }
            event => {
                self.on_adapter_event(&name, event);
                Ok(noop())
            }
        }
    }

    pub(crate) fn stage_forget_cached(
        &mut self,
        map: &mut IdentityMap,
        tokens: &mut Tokens,
        id: String,
    ) -> Result<Finish, RpcError> {
        let resource = self
            .resources
            .get(&id)
            .ok_or_else(|| provider::rejected("not_found", format!("no resource {id}")))?;
        if resource.available {
            return Err(provider::rejected(
                "invalid",
                "available resources require native forget",
            ));
        }
        let name = resource.adapter.clone();
        let identity = provider::identity(&name, &resource.instance, &resource.facts);
        let (ids, _) = map.forget_cached(&identity)?;
        expire(tokens, &ids)?;
        Ok(Box::new(move |c, outcome| {
            if outcome.adopted() {
                if let Some(pending) = c.pending_facts.get_mut(&name) {
                    if pending
                        .get(&identity.reference)
                        .is_some_and(|(instance, facts)| {
                            instance == &identity.instance
                                && facts.incarnation == identity.incarnation
                        })
                    {
                        pending.remove(&identity.reference);
                        c.admission.remove_pending(&name, &identity.reference);
                    }
                }
                c.retire_visible_adopted(ids, "forgotten", None);
                c.reap_runtime_provider(&name);
            }
            outcome.identity_result()?;
            outcome.tokens.clone()?;
            Ok(json!({}))
        }))
    }

    pub(crate) fn stage_spawn(
        &mut self,
        map: &mut IdentityMap,
        tokens: &mut Tokens,
        name: String,
        facts: ResourceFacts,
        principal: Option<String>,
        bridge: bool,
        creation: crate::spawn_fence::Lease,
        binding: Option<crate::observation::Binding>,
    ) -> Result<Finish, RpcError> {
        creation.check(&name, &facts.backend_ref, &facts.incarnation)?;
        let reference = facts.backend_ref.clone();
        let incarnation = facts.incarnation.clone();
        let terminal = facts.kind == "terminal";
        let instance = self
            .providers
            .get(&name)
            .and_then(|p| p.info.as_ref())
            .ok_or_else(|| provider::indeterminate("spawn provider unavailable"))?
            .instance
            .clone();
        let identity = provider::identity(&name, &instance, &facts);
        // Creation is not a newer observation: preserve a sync/event that already won.
        let existing = map
            .lookup(&identity)
            .filter(|id| self.resources.contains_key(*id))
            .map(String::from);
        if binding.is_some()
            && (!terminal
                || existing.as_ref().is_some_and(|id| {
                    self.resources
                        .get(id)
                        .is_none_or(|r| !r.available || r.facts.kind != "terminal")
                }))
        {
            return Err(RpcError::new(
                "forbidden",
                "observation spawn did not record an available terminal",
            ));
        }
        let finish = if existing.is_none() {
            Some(self.stage_upsert(map, tokens, name.clone(), vec![facts], false)?)
        } else {
            None
        };
        let id = map
            .lookup(&identity)
            .ok_or_else(|| provider::indeterminate("spawn identity not prepared"))?
            .to_owned();
        if let Some(binding) = binding {
            map.bind_observation(&id, &identity, binding)?;
        }
        // Persist the launch assignment with this SAME prepared identity before replacement.
        // Keep publication in the finish closure: initial-null then the distinct stamp event.
        let principal = if terminal {
            let known = self
                .resources
                .get(&id)
                .and_then(|resource| resource.principal.clone());
            match known.or(principal) {
                Some(principal) => Some(map.bind_principal(&id, &identity, principal)?),
                None => map.recorded_principal(&id, &identity).map(String::from),
            }
        } else {
            None
        };
        // The dispatch witness was checked above. Our own replacement preparation can
        // retire an older life at this reference; it is not intervening native evidence.
        // While still holding the same core guard, hand off to a fresh window tracking
        // ONLY evidence after preparation. Both halves must pass; neither is inferred.
        drop(creation);
        let completion = self.creations.capture(&name)?;
        Ok(Box::new(move |c, outcome| {
            // Snapshot the intervening-evidence result before our own adopted retirement
            // removes the older visible row at this reference. No other core mutation can
            // interleave within this guard. Still reconcile every actual replacement.
            let completion_result = completion.check(&name, &reference, &incarnation);
            if let Some(finish) = finish {
                finish(c, outcome)?;
            } else {
                outcome.identity_result()?;
            }
            completion_result?;
            if c.shutdown.is_stopped() || !c.identities.active(&id) {
                return Err(provider::indeterminate(
                    "spawn identity retired while persisting",
                ));
            }
            if let Some(resource) = c.resources.get_mut(&id).filter(|r| {
                r.available && r.instance == instance && r.facts.incarnation == incarnation
            }) {
                // Keep the existing principal-only stamp event distinct from bridge/binding
                // observations: retained launch provenance witnesses this exact transition.
                let mut events = Vec::new();
                if terminal && principal.is_some() && resource.principal.is_none() {
                    resource.principal = principal;
                    events.push(resource.to_json());
                }
                if bridge && !resource.bridge {
                    resource.bridge = true;
                    events.push(resource.to_json());
                }
                if c.identities.has_observation(&id) && resource.observation != "bound" {
                    resource.observation = "bound";
                    events.push(resource.to_json());
                }
                for event in events {
                    c.emit("resource", event);
                }
            } else {
                return Err(provider::indeterminate(
                    "spawn resource unavailable after identity write",
                ));
            }
            Ok(json!(id))
        }))
    }
}

pub(crate) async fn adapter_event(
    core: &Shared,
    name: String,
    source: u64,
    event: AdapterEvent,
) -> RpcResult {
    let bytes = match &event {
        AdapterEvent::Snapshot(facts) => crate::limits::encoded_bytes(facts),
        AdapterEvent::Upsert(facts) => crate::limits::encoded_bytes(facts),
        _ => 256,
    };
    crate::identity_commit::submit(core, bytes, move |c, map, tokens| {
        if !c.providers.get(&name).is_some_and(|p| p.source == source) {
            return Err(RpcError::new("stale_generation", "provider source changed"));
        }
        c.stage_adapter_event(map, tokens, name, event)
    })
    .await
}
