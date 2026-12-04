"""Synthetic layout labels never qualify an effective feature or native load."""
import unittest
import test_package_preview_glue as fixtures


class LayoutBoundary(unittest.TestCase):
    def test_reviewed_layout_is_not_feature_lifecycle_or_loaded_evidence(self):
        f = fixtures.PackagePreview(); f.setUp(); self.addCleanup(f.doCleanups)
        # Deliberately stronger SYNTHETIC labels: still no per-feature native evidence.
        f.row['install_layouts'][0].update(native_execution='private-native', resume='qualified')
        result = f.assets.build(f.value, f.store, f.root)
        self.assertTrue(result['verify_installed'])
        self.assertTrue(all(not projection['qualified'] and not projection['admitted']
                            for projection in result['features'].values()))
        self.assertFalse(result['profile']['lifecycle_qualified'])
        self.assertNotIn('native_loaded', result)


if __name__ == '__main__': unittest.main()
