"""The laptop agent has only four files: tools.py must start there without the server's modules."""
import os, shutil, subprocess, sys, tempfile
d = tempfile.mkdtemp()
for f in ("daemon-agent.py", "tools.py", "wakeword.py", "screeninput.py"):
    if os.path.exists(f): shutil.copy(f, d)
r = subprocess.run([sys.executable, "-c", "import tools; assert 'open_app' in tools.available_functions and 'make_tool' not in tools.available_functions; print('ALL OK')"], cwd=d, capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": d})
shutil.rmtree(d)
print(r.stdout, r.stderr[-300:]); sys.exit(r.returncode)
