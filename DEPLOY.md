# Submit Tomato Live from Windows

## 1. Create the public repository first

Extract the ZIP to a new local folder, for example C:\Projects\tomato-live. Open PowerShell in the directory containing api.py. Keep the repository root at this level. Publish only after your brief has unlocked.

Install Git and GitHub CLI if needed, then reopen PowerShell.

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
```

The following command signs in through GitHub CLI when needed, initializes Git, commits an explicit source file list and creates a **public** timestamped repo under your account. Only run it in the newly extracted folder. Save both links printed at the end.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\publish.ps1
```

If the script stops after creating a local commit, use `git status` and `git remote -v`. With no remote, run `gh repo create tomato-live-submission --public --source=. --remote=origin --push`. If the correct origin exists, run `git push -u origin main`. Never paste a token into source files.

**Without GitHub CLI** use GitHub Desktop. Create a new repository, copy the extracted contents (including hidden files) into its folder, commit to main, select Publish repository and uncheck “Keep this code private”. Check that render.yaml and api.py appear at the top level in GitHub. Check the Public label and the creation date.

## 2. Deploy to Render

Open the Render link printed by the script or sign in at https://dashboard.render.com and choose New → Blueprint. Connect GitHub, select the new repo, branch main and render.yaml. Choose a unique service name if prompted. Review the free plan before applying. The Blueprint generates JWT_SECRET, enables EVAL_ENABLED=1 and sets the required webhook secret. Wait for Live. Copy the actual HTTPS service URL.

If the Blueprint option is unavailable choose New → Web Service, connect the same repository and use Python 3, one instance, build command `python -m pip install -r requirements.txt`, start command `python -m uvicorn api:app --host 0.0.0.0 --port $PORT --workers 1 --no-access-log`, health path /health and the environment variables in render.yaml. Generate a random JWT_SECRET in the dashboard. No model key is required. Do not enable auto-reload.

**Hosting tradeoff.** Free instances can sleep and lose local SQLite data across restarts or redeploys. Open /health before the evaluation. If durable storage and continuous uptime are required, select a paid single instance, attach a persistent disk mounted at /var/data and set DB=/var/data/tomato.db before testing. Never run multiple independent replicas with this SQLite configuration. This deployment is for synthetic evaluation data only. Disable it after review.

## 3. Check the deployed API

Run in the extracted project directory. This keeps the virtual environment outside OneDrive and requires no activation.

```powershell
$venv = "$env:LOCALAPPDATA\TomatoLive\submission-venv"
python -m venv $venv
$py = "$venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py -m pytest -q
$env:URL = "https://YOUR-ACTUAL-SERVICE.onrender.com"
Invoke-RestMethod "$env:URL/health"
Start-Process "$env:URL/docs"
& $py check_stream.py
```

Replace the sample URL with the actual service origin, without a trailing slash. The stream check creates a test customer, shop and rider and completes a paid test order. Run once on a fresh instance. Allow old riders to go offline for at least 60 seconds before repeating a test at the same coordinates.

## 4. Run the load test locally

Open a separate PowerShell in the project folder. Stop any older server on port 8000 first.

```powershell
& "$env:LOCALAPPDATA\TomatoLive\submission-venv\Scripts\python.exe" run_eval.py
```

In the original terminal run the following.

```powershell
$env:URL = "http://127.0.0.1:8000"
& $py simulate.py 300
```

For the 200-order version restart the evaluation server and omit 300. The local launcher creates a new test database per start. Do not use it as the production start command. If the client reports 500, read the terminal running the server for the exception.

## 5. Hand in

Submit the public GitHub repository URL, the HTTPS API origin and the /docs URL. Verify all three in a private browser window. Include the README with the repo. Do not submit localhost, JWT secrets, account tokens or a ZIP as the repository URL.
