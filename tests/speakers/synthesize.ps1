param([Parameter(Mandatory)][string]$Directory)
$ErrorActionPreference = 'Stop'
$sentences = @(
    'Heute mache ich einen Spaziergang und hole frisches Brot im Laden.',
    'Im Garten wachsen Blumen. Morgen werde ich meine Freunde besuchen.',
    'Kannst du mir bitte sagen, wie das Wetter am Wochenende wird?',
    'Am Nachmittag rollt ein roter Zug vom Bahnhof in die Stadt.'
)
$catalog = New-Object -ComObject SAPI.SpObjectTokenCategory
$catalog.SetId('HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices', $false)
foreach ($name in 'Hedda', 'Stefan', 'Katja') {
    $voice = New-Object -ComObject SAPI.SpVoice
    $voice.Voice = @($catalog.EnumerateTokens() | Where-Object { $_.Id -match $name })[0]
    for ($i = 0; $i -lt $sentences.Length; $i++) {
        $wav = New-Object -ComObject SAPI.SpFileStream
        $wav.Format.Type = 18 # SAPI 16 kHz, mono, signed PCM16
        $wav.Open((Join-Path $Directory "$name-$i.wav"), 3)
        try {
            $voice.AudioOutputStream = $wav
            [void]$voice.Speak($sentences[$i])
        } finally {
            $wav.Close()
        }
    }
}
