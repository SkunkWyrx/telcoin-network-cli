import importlib.util
import inspect
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts/pool'))
spec=importlib.util.spec_from_file_location('native_rollout',ROOT/'scripts/pool/roll-native-health.py')
roll=importlib.util.module_from_spec(spec);spec.loader.exec_module(roll)


class NativeRolloutTests(unittest.TestCase):
    def test_instrumentation_preserves_identity_and_rpc_arguments(self):
        source=(ROOT/'src/docker/entrypoint.sh').read_text()
        # Simulate the running entrypoint before instrumentation was available.
        source=source[:source.index('NATIVE_ARGS=()')]+source[source.index('exec "$BINARY" node -vvv'):]
        source=source.replace('    "${NATIVE_ARGS[@]}" \\\n','')
        changed=roll.instrument(source)
        self.assertEqual(changed.count('--metrics'),1)
        self.assertIn('--metrics 127.0.0.1:9101 --healthcheck 127.0.0.1:8080',changed)
        self.assertEqual(roll.instrument(changed),changed)
        self.assertIn('--http.api "$HTTP_API"',changed)
        self.assertIn('Observer keys/config already exist',changed)

    def test_unrecognized_or_conflicting_entrypoint_is_rejected(self):
        for source in ['unknown', 'exec "$BINARY" node -vvv \\\n --metrics 0.0.0.0:9101']:
            with self.assertRaises(ValueError):roll.instrument(source)

    def test_guest_program_compiles(self):
        source=roll.GUEST.replace('__INSTRUMENT__',inspect.getsource(roll.instrument)).replace('__PAYLOAD__',repr({}))
        compile(source.split("<<'ROLL'\n",1)[1].rsplit('\nROLL',1)[0],'<rollout>','exec')


if __name__=='__main__':unittest.main()
