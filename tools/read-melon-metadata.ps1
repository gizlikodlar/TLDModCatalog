param([string]$Cecil, [string]$InputFile)
$ErrorActionPreference = 'Stop'
Add-Type -Path $Cecil
$results = foreach ($path in (Get-Content -LiteralPath $InputFile -Raw | ConvertFrom-Json)) {
  try {
    $assembly = [Mono.Cecil.AssemblyDefinition]::ReadAssembly($path)
    try {
      $games = @($assembly.CustomAttributes | Where-Object {$_.AttributeType.FullName -eq 'MelonLoader.MelonGameAttribute'} | ForEach-Object {
        [pscustomobject]@{developer=[string]$_.ConstructorArguments[0].Value; game=[string]$_.ConstructorArguments[1].Value}
      })
      $references = @($assembly.MainModule.AssemblyReferences | ForEach-Object {
        [pscustomobject]@{name=$_.Name; version=$_.Version.ToString()}
      })
      foreach ($attribute in $assembly.CustomAttributes) {
        if ($attribute.AttributeType.FullName -ne 'MelonLoader.MelonInfoAttribute' -or $attribute.ConstructorArguments.Count -lt 4) { continue }
        [pscustomobject]@{path=$path; assembly=$assembly.Name.Name; assemblyVersion=$assembly.Name.Version.ToString(); name=[string]$attribute.ConstructorArguments[1].Value; version=[string]$attribute.ConstructorArguments[2].Value; author=[string]$attribute.ConstructorArguments[3].Value; targetGames=$games; references=$references}
      }
    } finally { $assembly.Dispose() }
  } catch { continue }
}
ConvertTo-Json -InputObject @($results) -Compress -Depth 7
