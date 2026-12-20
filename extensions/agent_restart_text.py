"""Shared restart disclosures; presentation never supplies lifecycle authority."""
NOTICE = ('Protected launch-notice links follow only an attested same-session successor; Off and pause still win. '
          'Notice and ordinary inbox outcomes are reported separately. Earlier input is never replayed.')
EXTERNAL_PATH = 'external idle check'
LEGACY_PATH = 'bridge publication wait'
LEGACY_NOTICE = ("This older agent has no native idle guard. Wait until the agent's bridge reports its turn finished "
                 'with nothing queued, or give a separate per-agent human confirmation. This coalesced bridge report '
                 'is not a native event-bound queue or quiescence proof; sends made directly through resource.invoke are not held.')
HUMAN_CONFIRM = 'Restart now (I can see it is idle)'
EXTERNAL_RISK = ('This agent is missing the safe restart check; vqro checks native status after draining local input, '
              'but a message sent to it by some other route at the same moment could be cut off.')
CAPABILITY_REFUSAL = ('This older or custom bridge is missing a native restart guard and a fresh idle check. '
                      'Waiting until idle will not add those capabilities. Nothing restarted.')
FRESH_REFUSAL = ('This agent cannot prove it is idle right now; restart it after it finishes, or stop it yourself.')
CUSTOM_GUARD_NOTE = 'A custom bridge_argv must load the restart guard itself to get the safe path.'
