# Run from a freshly extracted submission directory after the brief unlocks.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE" }
}
Get-Command git,gh | Out-Null
& gh auth status
if ($LASTEXITCODE -ne 0) { Invoke-Checked gh @("auth","login","--hostname","github.com","--git-protocol","https","--web") }
Invoke-Checked gh @("auth","setup-git")
$login = gh api user --jq .login
if ($LASTEXITCODE -ne 0 -or !$login) { throw "Sign in with gh auth login first." }
if (Test-Path .git) { throw "Use a freshly extracted folder to avoid publishing other commits." }
Invoke-Checked git @("init","-b","main")
Invoke-Checked git @("config","user.name",$login)
Invoke-Checked git @("config","user.email","$login@users.noreply.github.com")
Invoke-Checked git @("add","--",".github/workflows/tests.yml",".gitattributes",".gitignore",".dockerignore","Dockerfile","README.md","DEPLOY.md","requirements.txt","render.yaml","run.sh","publish.ps1","api.py","dispatch.py","intent.py","support.py","routing.py","simulate.py","test_api.py","check_stream.py","run_eval.py")
Invoke-Checked git @("commit","-m","Build Tomato Live dispatch and tracking backend")
$name = "tomato-live-" + (Get-Date -Format "yyyyMMdd-HHmmss")
Invoke-Checked gh @("repo","create","$login/$name","--public","--source=.","--remote=origin","--push")
Write-Host "Repository https://github.com/$login/$name"
Write-Host "Deploy with https://render.com/deploy?repo=https://github.com/$login/$name"
