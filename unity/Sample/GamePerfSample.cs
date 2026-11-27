using GamePerf;
using UnityEngine;

// 最小接入示例：挂到场景里任意 GameObject 上即可（约 20 行）。
public sealed class GamePerfSample : MonoBehaviour
{
    void Awake()
    {
        GamePerfMonitor monitor = GamePerfMonitor.EnsureInstance();
        monitor.targetFps = 60;
        monitor.notes = "sample scene";
        monitor.StartCapture();
    }

    void Update()
    {
        if (Input.GetKeyDown(KeyCode.F1)) PerfMarkers.Marker("CombatStart");
        if (Input.GetKeyDown(KeyCode.F2)) PerfMarkers.MarkerEnd("CombatStart");
        if (Input.GetKeyDown(KeyCode.F3)) PerfMarkers.Note("checkpoint");
        if (Input.GetKeyDown(KeyCode.F4)) GamePerfMonitor.Instance.StopCapture();
    }
}
