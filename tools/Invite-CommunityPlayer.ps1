param([Parameter(Mandatory=$true)][string]$Config, [string]$PlayerName)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName Microsoft.VisualBasic
Add-Type -AssemblyName System.IO.Compression.FileSystem
try {
    $settings = Get-Content -LiteralPath $Config -Raw | ConvertFrom-Json
    if (!$PlayerName) { $PlayerName = [Microsoft.VisualBasic.Interaction]::InputBox('Name this player invitation (letters, numbers, spaces or dashes). Each player needs their own invitation.', 'Invite a PSU player', '') }
    if (!$PlayerName) { exit 0 }
    if ($PlayerName -notmatch '^[A-Za-z0-9][A-Za-z0-9 _-]{0,39}$') { throw 'Use 1-40 letters, numbers, spaces or dashes.' }
    if (!(Test-Path -LiteralPath $settings.package)) { throw 'Build the online player package first.' }
    $inviteId = [guid]::NewGuid().ToString('N')
    $inviteFolder = Join-Path $settings.invites ($PlayerName + '-' + $inviteId.Substring(0,8))
    New-Item -ItemType Directory -Path $inviteFolder | Out-Null
    $profilePath = Join-Path $inviteFolder 'player.psu-profile.json'
    $remoteProfile = '/var/lib/psu-community/invites/' + $inviteId + '.json'
    $sshOptions = @('-i',$settings.identity,'-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o',('UserKnownHostsFile=' + $settings.known_hosts),'-o','ConnectTimeout=15')
    if ($settings.server -notmatch '^[A-Za-z0-9.-]+$') { throw 'Invalid configured server address.' }
    $remoteCommand = 'umask 077; runuser -u psu-community -- python3 /srv/psu-community/tools/run-community-server.py --state-dir /var/lib/psu-community add-player --profile ' + $remoteProfile + ' --server ' + $settings.server
    $created = & $settings.ssh @sshOptions $settings.host $remoteCommand
    if ($LASTEXITCODE) { throw 'Could not create an invitation. Check SSH access and internet connectivity.' }
    & $settings.scp @sshOptions ($settings.host + ':' + $remoteProfile) $profilePath
    if ($LASTEXITCODE) { throw ('The account was created but download failed. Its invitation is retained on the server at ' + $remoteProfile) }
    $zipPath = Join-Path $inviteFolder ('PSU-Online-' + $PlayerName.Replace(' ','-') + '.zip')
    Copy-Item -LiteralPath $settings.package -Destination $zipPath
    $archive = [IO.Compression.ZipFile]::Open($zipPath, [IO.Compression.ZipArchiveMode]::Update)
    try { [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $profilePath, 'player.psu-profile.json') | Out-Null } finally { $archive.Dispose() }
    [ordered]@{name=$PlayerName;created_utc=[DateTime]::UtcNow.ToString('o');remote_profile=$remoteProfile;archive=$zipPath;account_result=($created -join ' ')} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $inviteFolder 'admin-record.json') -Encoding utf8
    & $settings.ssh @sshOptions $settings.host 'systemctl start psu-community-backup.service'
    if ($LASTEXITCODE) { throw ('Invitation is ready at ' + $zipPath + ', but the immediate backup failed. The daily backup remains scheduled.') }
    if ($PSBoundParameters.ContainsKey('PlayerName')) { Write-Output "Private invitation package created: $zipPath" }
    else { [Windows.Forms.MessageBox]::Show("Invitation ready. Privately send this ZIP to this player only.`n`n$zipPath", 'PSU player invitation') | Out-Null; Start-Process -FilePath 'explorer.exe' -ArgumentList ('/select,"' + $zipPath + '"') }
} catch {
    if ($PSBoundParameters.ContainsKey('PlayerName')) { throw }
    [Windows.Forms.MessageBox]::Show($_.Exception.Message, 'PSU invitation failed', 'OK', 'Error') | Out-Null
    exit 1
}
