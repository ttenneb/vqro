"""Observer-output -> real resume builder: native ids are not public shorthand."""
import copy
import unittest
import test_pi_restore as fixture
from agent_restore import session_observation_changes
from pi_restore import resume_parameters

PROFILE=['pi','--mode','rpc','--provider','local','--model','model-a','--thinking','low']


def observed_parameters(model,profile=None):
    old={'runtime':'pi','model':{'id':'model-a','effort':'low'},
         'session':{'id':'native','native':{'file':'/native/history.jsonl'},'model':{'id':'model-a','effort':'low'}}}
    resource={'kind':'agent','state':'live','available':True,'data':{'agent':{'lifecycle':'live',
        'session':dict(copy.deepcopy(old['session']),model=copy.deepcopy(model))}}}
    saved=dict(old,**session_observation_changes(old,resource,False))
    case=fixture.Restore(); case.setUp(); call=case.call
    def settings(method,args):
        if method=='workspace.get' and args['key']=='doc/settings/pi':
            return {'value':{'runtimes':[{'name':'pi','argv':list(PROFILE if profile is None else profile)}]},'version':1}
        return call(method,args)
    case.ext.vqro.call=settings; case.record.update(saved)
    argv=resume_parameters(case.ext,case.record)['argv']
    native=argv[argv.index('--')+1:]
    return saved,native


class NativeSelectors(unittest.TestCase):
    def test_observed_punctuation_ids_reach_native_parser_as_exact_literal_ids(self):
        for model in ('qwen3:8b','qwen[local]','@cf/meta/llama'):
            with self.subTest(model=model):
                saved,argv=observed_parameters({'id':model,'effort':'high','native':{'provider':'local'}})
                self.assertTrue(saved['resume_current_model'])
                self.assertEqual(argv,['pi','--mode','rpc','--provider','local','--session','/native/history.jsonl',
                    '--model',model,'--thinking','high'])

    def test_actual_partial_observer_output_replaces_known_provider_without_inventing_effort(self):
        model={'id':'model-b','native':{'provider':'other-local'}}
        saved,argv=observed_parameters(model)
        self.assertEqual(saved['model'],model); self.assertNotIn('effort',saved['model'])
        self.assertEqual(argv,['pi','--mode','rpc','--thinking','low','--provider','other-local',
            '--session','/native/history.jsonl','--model','model-b'])
        self.assertEqual(argv.count('--model'),1); self.assertEqual(argv.count('--provider'),1)

    def test_no_explicit_provider_uses_one_qualified_native_selector(self):
        _,argv=observed_parameters({'id':'qwen3:8b','effort':'high','native':{'provider':'local'}},
            ['pi','--mode','rpc','--model','model-a','--thinking','low'])
        self.assertEqual(argv,['pi','--mode','rpc','--session','/native/history.jsonl',
            '--model','local/qwen3:8b','--thinking','high'])


if __name__=='__main__': unittest.main()
