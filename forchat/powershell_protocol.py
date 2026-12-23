"""PowerShell runspace driver shared by worker and desktop sessions."""

COMMAND = r"""
    $forchatCode = 0
    $forchatStepCodes = [Collections.Generic.List[int]]::new()
    $forchatSavedMedia = $env:FORCHAT_TEST_MEDIA
    $forchatSavedGitAction = $env:GIT_REFLOG_ACTION
    $forchatMediaOption = $forchatRequest.mediaOption
    try {
        if ($forchatRequest.reflogAction) { $env:GIT_REFLOG_ACTION = $forchatRequest.reflogAction }
        if ($forchatRequest.mediaMode) { $env:FORCHAT_TEST_MEDIA = $forchatRequest.mediaMode }
        if ($forchatMediaOption) {
            $env:NODE_OPTIONS = ($forchatMediaOption + ' ' + $env:NODE_OPTIONS).Trim()
        }
        $forchatDirectory = $forchatRequest.cwd
        if ($forchatUseProjectDrive) {
            $forchatDirectory = 'Project:\' + $forchatDirectory.Substring($projectRoot.Length).TrimStart('\')
        }
        if ((Get-Location).ProviderPath -ne $forchatRequest.cwd) {
            Microsoft.PowerShell.Management\Set-Location -LiteralPath $forchatDirectory -ErrorAction Stop
        }
        $env:FORCHAT_COMMAND_WITNESS = $forchatRequest.witness
        if ($forchatRequest.hidden) {
            $PSDefaultParameterValues['Start-Process:WindowStyle'] = 'Hidden'
        } else {
            $PSDefaultParameterValues.Remove('Start-Process:WindowStyle')
        }
        # A dot-sourced block can report success to its caller even when its
        # final cmdlet emitted a non-terminating error. Read $? inside the block.
        if ($null -ne $forchatRequest.argv) {
            $forchatScript = {
                # Use the same lookup hooks as native commands in shell text. Get-Command
                # enumerates the Store alias even when the session has a Python fallback.
                $forchatName = $forchatRequest.argv[0]
                $forchatProgram = $ExecutionContext.InvokeCommand.GetCommand(
                    $forchatName, [System.Management.Automation.CommandTypes]::Application)
                if (-not $forchatProgram -and $forchatName -eq 'py') { $forchatProgram = $forchatPyFallback }
                if (-not $forchatProgram) { throw "Executable not found: $forchatName" }
                $forchatArguments = @($forchatRequest.argv | Select-Object -Skip 1)
                if ($forchatRequest.mediaMode -eq 'synthetic' -and $env:ELECTRON_RUN_AS_NODE -ne '1' -and
                    [IO.Path]::GetFileNameWithoutExtension($forchatName) -in @('electron','chrome','chromium','msedge') -and
                    -not ($forchatArguments -match '^--use-fake-device-for-media-stream(=|$)')) {
                    $forchatArguments = @('--use-fake-device-for-media-stream') + $forchatArguments
                }
                # Legacy native argument passing drops empty strings and consumes embedded
                # quotes. Escape for the native parser only, never for cmd or PowerShell text.
                if ($PSVersionTable.PSVersion.Major -le 5 -and
                    ($forchatProgram -is [scriptblock] -or $forchatProgram.Path -like '*.exe')) {
                    $forchatArguments = @(foreach ($forchatArg in $forchatArguments) {
                        if ($forchatArg -eq '') { '""' }
                        else { $forchatArg -replace '(\\*)"', '$1$1\"' }
                    })
                }
                & $forchatProgram @forchatArguments
                $forchatScriptOk = $?
            }
        } else {
            $forchatText = $forchatRequest.script + "`n`$forchatScriptOk = `$?"
            $forchatScript = [scriptblock]::Create($forchatText)
            # PowerShell silently replaces a declared $args parameter with the automatic
            # unbound argument list. Only correct the actual Start-Process argument node.
            if ($forchatRequest.local -and $forchatText -match '-ArgumentList\s+\$args\b') {
                $forchatOffsets = & { foreach ($fn in $forchatScript.Ast.FindAll({
                    param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst]
                }, $false)) {
                    if ($fn.Parameters.Name.VariablePath.UserPath -notcontains 'args') { continue }
                    foreach ($cmd in $fn.Body.FindAll({
                        param($node) $node -is [Management.Automation.Language.CommandAst] -and
                            $node.GetCommandName() -eq 'Start-Process'
                    }, $false)) {
                        $elements = $cmd.CommandElements
                        for ($i=1; $i -lt $elements.Count; $i++) {
                            if ($elements[$i-1].Extent.Text -eq '-ArgumentList' -and $elements[$i].Extent.Text -eq '$args') {
                                $elements[$i].Extent.StartOffset
                            }
                        }
                    }
                } }
                foreach ($forchatOffset in ($forchatOffsets | Microsoft.PowerShell.Utility\Sort-Object -Descending)) {
                    $forchatBound = '$(if ($args.Count) { $args } else { $PSBoundParameters["args"] })'
                    $forchatText = $forchatText.Remove($forchatOffset,5).Insert($forchatOffset,$forchatBound)
                }
                $forchatScript = [scriptblock]::Create($forchatText)
            }
            # Windows PowerShell's UTF8 encoder always adds a BOM. Only adapt simple
            # text pipelines, keeping the file expression and all quoted data intact.
            if ($forchatRequest.local -and $PSVersionTable.PSVersion.Major -le 5 -and
                $forchatText -match 'utf8NoBOM') {
                $forchatWriters = $forchatScript.Ast.FindAll({
                    param($n)
                    if ($n -isnot [Management.Automation.Language.CommandAst]) { return $false }
                    $a = $n.CommandElements
                    $a.Count -eq 5 -and $a[0].Extent.Text -eq 'Out-File' -and
                        $a[1].Extent.Text -eq '-FilePath' -and $a[3].Extent.Text -eq '-Encoding' -and
                        $a[4].Extent.Text -eq 'utf8NoBOM' -and !$n.Redirections.Count
                }, $false)
                $forchatWriter = '& {param($FilePath,$Encoding)
                    $p=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($FilePath)
                    $s=$input | Microsoft.PowerShell.Utility\Out-String
                    [IO.File]::WriteAllText($p,$s,[Text.UTF8Encoding]::new($false))}'
                foreach ($forchatItem in ($forchatWriters | Microsoft.PowerShell.Utility\Sort-Object { $_.Extent.StartOffset } -Descending)) {
                    $forchatOffset = $forchatItem.Extent.StartOffset
                    $forchatText = $forchatText.Remove($forchatOffset,8).Insert($forchatOffset,$forchatWriter)
                }
                $forchatScript = [scriptblock]::Create($forchatText)
            }
            # Select-Object normally stops upstream early. For a finite native
            # command that loses its real exit code and can interrupt the test.
            if ($forchatRequest.local) {
                $forchatChanges = & {
                    $statements = $forchatScript.Ast.EndBlock.Statements
                    $explicit = $forchatRequest.script -match '\$\?|(?i)\b(?:if|while|switch|exit|trap|catch|return)\b.+\$LASTEXITCODE'
                    foreach ($pipeline in $forchatScript.Ast.FindAll({
                        param($p) $p -is [Management.Automation.Language.PipelineAst]
                    }, $false)) {
                        $first = $pipeline.PipelineElements[0]
                        if ($first -isnot [Management.Automation.Language.CommandAst]) { continue }
                        $name = $first.GetCommandName()
                        if ($name -in ('Get-ChildItem', 'ls', 'dir', 'gci')) {
                            $seenForce = $false
                            foreach ($item in $first.CommandElements) {
                                if ($item -is [Management.Automation.Language.CommandParameterAst] -and
                                    $item.Extent.Text -eq '-Force') {
                                    if ($seenForce) { @{index=$item.Extent.StartOffset; remove=6; value=''} }
                                    $seenForce = $true
                                }
                            }
                        }
                        if (!$name -or $name -notmatch '(?i)(^|[\\/])(?:node|npm|pnpm|npx|yarn|py|python(?:3)?|pytest|git|tsc|vitest|cargo|go|dotnet|make|cmake|java|javac|mvn|gradle)(?:\.exe|\.cmd|\.ps1)?$') { continue }
                        if ($first.Extent.Text -notmatch '(?i)(?:--watch\b|\s-w\b|--follow\b)') {
                            foreach ($part in $pipeline.PipelineElements) {
                                if ($part -isnot [Management.Automation.Language.CommandAst] -or
                                    $part.GetCommandName() -notin ('Select-Object','select','Microsoft.PowerShell.Utility\Select-Object')) { continue }
                                $params = $part.CommandElements.ParameterName
                                if ($params -contains 'First' -and $params -notcontains 'Wait') {
                                    @{index=$part.CommandElements[0].Extent.EndOffset; value=' -Wait'}
                                }
                            }
                        }
                        # Instrument independent top-level statements only. Do not
                        # change pipeline chains, conditionals or explicit $? handling.
                        if (!$explicit -and $statements.Count -gt 2 -and
                            $statements -contains $pipeline -and $pipeline -ne $statements[-2] -and
                            $pipeline.Extent.Text -notmatch '--%') {
                            @{index=$pipeline.Extent.EndOffset; value='; [void]$forchatStepCodes.Add([int]$LASTEXITCODE)'}
                        }
                    }
                }
                if ($forchatChanges) {
                    foreach ($edit in ($forchatChanges | Microsoft.PowerShell.Utility\Sort-Object index -Descending)) {
                        if ($edit['remove']) { $forchatText = $forchatText.Remove($edit.index, $edit['remove']) }
                        $forchatText = $forchatText.Insert($edit.index,$edit.value)
                    }
                    $forchatScript = [scriptblock]::Create($forchatText)
                }
            }
        }
        $forchatScriptOk = $null
        $global:LASTEXITCODE = $null
        $forchatPreviousError = if ($Error.Count) { $Error[0] } else { $null }
        if ($forchatRequest.operator) {
            # Leave native output on the console pipe so prompts without LF reach the user.
            . $forchatScript | Microsoft.PowerShell.Core\Out-Default
        } else {
            # A headless console's narrow default table drops the end of worktree paths.
            . $forchatScript | Microsoft.PowerShell.Utility\Out-String -Stream -Width 4096 |
                Microsoft.PowerShell.Core\Out-Default
        }
        $forchatOk = $?
        if ($null -ne $forchatScriptOk) { $forchatOk = $forchatScriptOk }
        if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { $forchatCode = $LASTEXITCODE }
        elseif (-not $forchatOk) {
            # Windows PowerShell 5.1 treats native stderr as a failed pipeline,
            # even when a tool only logged progress and exited successfully.
            $forchatDiagnosticsOnly = $false
            if ($LASTEXITCODE -eq 0 -and $PSVersionTable.PSVersion.Major -le 5) {
                foreach ($forchatRecord in $Error) {
                    if ([object]::ReferenceEquals($forchatRecord, $forchatPreviousError)) { break }
                    $forchatDiagnosticsOnly = $forchatRecord.FullyQualifiedErrorId -in
                        @('NativeCommandError', 'NativeCommandErrorMessage')
                    if (-not $forchatDiagnosticsOnly) { break }
                }
            }
            if (-not $forchatDiagnosticsOnly) { $forchatCode = 1 }
        }
        if (!$forchatCode) {
            foreach ($forchatPreviousCode in $forchatStepCodes) {
                if ($forchatPreviousCode) { $forchatCode = $forchatPreviousCode; break }
            }
        }
    } catch {
        $forchatCode = 1
        [Console]::Error.WriteLine($_.ToString())
    } finally {
        if ($forchatRequest.reflogAction) { $env:GIT_REFLOG_ACTION = $forchatSavedGitAction }
        if ($forchatRequest.mediaMode) { $env:FORCHAT_TEST_MEDIA = $forchatSavedMedia }
        if ($forchatMediaOption -and $env:NODE_OPTIONS -and $env:NODE_OPTIONS.StartsWith($forchatMediaOption)) {
            $env:NODE_OPTIONS = $env:NODE_OPTIONS.Substring($forchatMediaOption.Length).TrimStart()
        }
    }
"""

LOOP = r"""
$forchatSpace = $null
if ($forchatLocal) {
    $forchatPipe = [IO.Pipes.AnonymousPipeClientStream]::new([IO.Pipes.PipeDirection]::In, $forchatHandle)
    $forchatInput = [IO.StreamReader]::new($forchatPipe, [Text.Encoding]::UTF8)
    # A stopped pipeline must not destroy the runspace or earlier background jobs.
    $forchatSpace = [RunspaceFactory]::CreateRunspace($Host)
    $forchatSpace.Open()
    $forchatState = $forchatSpace.SessionStateProxy
} else {
    $forchatInput = [Console]::In
}
while ($null -ne ($forchatLine = $forchatInput.ReadLine())) {
    $forchatRequest = ConvertFrom-Json -InputObject $forchatLine
    if ($null -ne $forchatRequest.setup) {
        if ($forchatRequest.stopSignal) { [Console]::InputEncoding = [Text.UTF8Encoding]::new($false) }
        if ($forchatLocal -and $null -ne $forchatRequest.setup.environment) {
            $forchatEnv = $forchatRequest.setup.environment
            foreach ($key in [Environment]::GetEnvironmentVariables().Keys) {
                if ($null -eq $forchatEnv.PSObject.Properties[$key]) {
                    [Environment]::SetEnvironmentVariable($key, $null)
                }
            }
            foreach ($entry in $forchatEnv.PSObject.Properties) {
                [Environment]::SetEnvironmentVariable($entry.Name, [string]$entry.Value)
            }
            $forchatRequest.setup.environment = $null
        }
        $forchatCommand = [scriptblock]::Create($forchatRequest.setup.command)
        $forchatStartup = [scriptblock]::Create($forchatRequest.setup.prelude)
        if ($null -eq $forchatSpace) { . $forchatStartup }
    }
    $forchatTimedOut = $false
    $forchatStepCodes = $null
    if ($null -eq $forchatSpace) {
        . $forchatCommand
        $forchatCwd = (Get-Location).ProviderPath
    } else {
        $forchatPipeline = [PowerShell]::Create()
        $forchatBreak = $null
        $manualPipe = $null
        $priorInput = $null
        try {
            if ($forchatRequest.operatorPipe) {
                $manualPipe = [IO.Pipes.AnonymousPipeClientStream]::new(
                    [IO.Pipes.PipeDirection]::In, [string]$forchatRequest.operatorPipe)
                if (-not ('ForChatInput' -as [type])) {
                    Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ForChatInput {
    [DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int id);
    [DllImport("kernel32.dll")] public static extern bool SetStdHandle(int id, IntPtr handle);
}
'@
                }
                $priorHandle = [ForChatInput]::GetStdHandle(-10)
                $priorInput = [Console]::In
                if (![ForChatInput]::SetStdHandle(-10,$manualPipe.SafePipeHandle.DangerousGetHandle())) {
                    throw 'Unable to attach terminal input.'
                }
                [Console]::SetIn([IO.StreamReader]::new($manualPipe, [Text.Encoding]::UTF8))
            }
            $forchatPipeline.Runspace = $forchatSpace
            $forchatState.SetVariable("forchatRequest", $forchatRequest)
            if ($null -ne $forchatStartup) {
                [void]$forchatPipeline.AddScript($forchatStartup.ToString(), $false).AddStatement()
                $forchatStartup = $null
            }
            [void]$forchatPipeline.AddScript($forchatCommand.ToString(), $false)
            if ($forchatRequest.stopSignal) {
                $forchatBreak = [Threading.EventWaitHandle]::OpenExisting($forchatRequest.stopSignal)
            }
            $forchatTask = $forchatPipeline.BeginInvoke()
            $forchatFinished = 0
            if ($forchatBreak) {
                $forchatFinished = [Threading.WaitHandle]::WaitAny(
                    [Threading.WaitHandle[]]@($forchatTask.AsyncWaitHandle,$forchatBreak), [int]$forchatRequest.timeoutMs)
            } elseif (!$forchatTask.AsyncWaitHandle.WaitOne([int]$forchatRequest.timeoutMs)) {
                $forchatFinished = [Threading.WaitHandle]::WaitTimeout
            }
            if ($forchatFinished -ne 0) {
                $forchatTimedOut = $forchatFinished -eq [Threading.WaitHandle]::WaitTimeout
                $forchatPipeline.Stop()
                $forchatCode = if ($forchatTimedOut) { 1 } else { 130 }
            } else {
                [void]$forchatPipeline.EndInvoke($forchatTask)
                $forchatCode = $forchatState.GetVariable("forchatCode")
                $forchatStepCodes = $forchatState.GetVariable("forchatStepCodes")
            }
        } catch {
            $forchatCode = 1
            [Console]::Error.WriteLine($_.ToString())
        } finally {
            if ($null -ne $priorInput) {
                [void][ForChatInput]::SetStdHandle(-10,$priorHandle)
                [Console]::SetIn($priorInput)
            }
            if ($manualPipe) { $manualPipe.Dispose() }
            if ($forchatBreak) { $forchatBreak.Dispose() }
            foreach ($forchatError in $forchatPipeline.Streams.Error) {
                [Console]::Error.WriteLine($forchatError.ToString())
            }
            $forchatPipeline.Dispose()
        }
        $forchatCwd = $forchatState.Path.CurrentFileSystemLocation.ProviderPath
    }
    $forchatMeta = @{
        code = $forchatCode; cwd = $forchatCwd; timedOut = $forchatTimedOut; steps = $forchatStepCodes
    }
    if ($forchatRequest.operator -or $forchatRequest.local) { $forchatMeta.environment = [Environment]::GetEnvironmentVariables() }
    $forchatResult = ConvertTo-Json -Compress -Depth 4 -InputObject $forchatMeta
    [Console]::Error.WriteLine()
    [Console]::Error.WriteLine($forchatRequest.marker)
    [Console]::Out.WriteLine()
    [Console]::Out.WriteLine($forchatRequest.marker + $forchatResult)
}
"""
