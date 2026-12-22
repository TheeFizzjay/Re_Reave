$ErrorActionPreference = "Stop"
$project = Join-Path $PSScriptRoot "ReaveCommunity.Client.csproj"
$loader = Join-Path $PSScriptRoot "lib/MelonLoader.dll"
if (Test-Path $loader) {
  dotnet build $project -c Release -p:MelonLoaderDll="$loader"
} else {
  dotnet build $project -c Release
}
Write-Host "Output: client/bin/Release/netstandard2.0/ReaveCommunity.Client.dll"
