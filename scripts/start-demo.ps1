param([switch]$UpdateDashboard, [switch]$UpdateApi)
& "$PSScriptRoot/start-byok.ps1" -Mode demo -UpdateDashboard:$UpdateDashboard -UpdateApi:$UpdateApi
