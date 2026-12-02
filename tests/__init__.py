"""Automated tests for RepoPilot's evaluation and reporting layer."""

import os
import tempfile

# Importing dashboard.app opens the CodeImpact state folder (reports, remembered
# model key). Point it at a throwaway folder so tests never touch the user's own.
os.environ.setdefault('CODEIMPACT_STATE_DIR', tempfile.mkdtemp(prefix='codeimpact-test-state-'))
