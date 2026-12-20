"""Shared restart disclosures; presentation never supplies lifecycle authority."""
NOTICE = 'Launch-notice relations to and from this agent do not carry over yet.'
EXTERNAL_PATH = 'external idle check'
LEGACY_PATH = 'native settlement wait'
LEGACY_NOTICE = ('This older agent cannot confirm it is idle. It waits for a new native settlement with an empty '
                 'queue, or a per-agent human confirmation; no fresh native idle proof is claimed.')
HUMAN_CONFIRM = 'Restart now (I can see it is idle)'
EXTERNAL_RISK = ('This agent is missing the safe restart check; vqro checks native status after draining local input, '
              'but a message sent to it by some other route at the same moment could be cut off.')
CAPABILITY_REFUSAL = ('This older or custom bridge is missing a native restart guard and a fresh idle check. '
                      'Waiting until idle will not add those capabilities. Nothing restarted.')
FRESH_REFUSAL = ('This agent cannot prove it is idle right now; restart it after it finishes, or stop it yourself.')
CUSTOM_GUARD_NOTE = 'A custom bridge_argv must load the restart guard itself to get the safe path.'
