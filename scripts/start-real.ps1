param([switch]$UpdateDashboard, [switch]$UpdateApi)
& "$PSScriptRoot/start-byok.ps1" -Mode real -UpdateDashboard:$UpdateDashboard -UpdateApi:$UpdateApi
