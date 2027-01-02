# Invoke only the enabled launch button of the visible Zwift Launcher window.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$button = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Button)
Get-Process -Name ZwiftLauncher -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.MainWindowTitle -eq 'Zwift Launcher' -and $_.MainWindowHandle -ne 0) {
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($_.MainWindowHandle)
        foreach ($item in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $button)) {
            if ($item.Current.Name -match '^LET.S GO$' -and $item.Current.IsEnabled -and !$item.Current.IsOffscreen) {
                $action = $item.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
                $action.Invoke()
                exit 0
            }
        }
    }
}
exit 1
