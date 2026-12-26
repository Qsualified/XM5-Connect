import QtQuick
import QtQuick3D
import QtQuick3D.AssetUtils

Rectangle {
    id: stage
    color: "#0b0b0d"
    property url asset
    property bool loaded: false
    property color accent: "#e8e2d6"
    property bool active: false
    property bool online: false
    property string mode: "off"
    property int page: 3
    readonly property bool lightFinish: true
    readonly property bool blueFinish: false
    property real spin: 0
    property real returnYaw: 0
    property int moveTime: 760
    NumberAnimation {
        id: settle
        target: stage
        property: "returnYaw"
        to: 0
        duration: stage.moveTime
        easing.type: Easing.InOutSine
    }
    property real yaw: 0
    property real pitch: 0
    property real phase: 0
    property double touched: Date.now()
    property double previous: 0
    property int slowFrames: 0
    signal unavailable()
    readonly property bool battery: page === 2
    readonly property bool eq: page === 1
    readonly property bool nc: page === 0
    readonly property bool hero: !battery && !eq && !nc
    readonly property bool ripple: online && mode === "amb"
    property real az: battery ? 29 : eq ? -45 : nc ? 53 : 36
    property real el: battery ? -27 : eq ? 9 : 10
    property real zoom: 1
    Behavior on zoom { NumberAnimation { duration: 110; easing.type: Easing.OutQuad } }
    Behavior on az { NumberAnimation { duration: stage.moveTime; easing.type: Easing.InOutSine } }
    Behavior on el { NumberAnimation { duration: stage.moveTime; easing.type: Easing.InOutSine } }
    function resetView() {
        settle.stop()
        spin = returnYaw = yaw = pitch = 0
        wake()
    }
    function wake() {
        touched = Date.now()
        previous = touched
        if (active) tick.start()
    }
    onActiveChanged: if (active) wake(); else tick.stop()
    onAssetChanged: wake()
    onModeChanged: wake()
    onOnlineChanged: {
        if (!online) { settle.stop(); returnYaw = 0; yaw = 0; pitch = 0; spin = 0 }
        wake()
    }
    onPageChanged: {
        // Match the camera easing when handing the idle rotation back to a
        // close-up. Continue from the current orientation on rapid tab changes.
        if (!hero || settle.running) {
            settle.stop()
            const current = returnYaw + yaw + spin
            returnYaw = current - 360 * Math.round(current / 360)
            yaw = 0
            spin = 0
            settle.start()
        }
        wake()
    }
    Timer {
        id: tick
        interval: drag.pressed || Math.abs(stage.yaw) + Math.abs(stage.pitch) > .02 ? 16 : 33
        repeat: true
        onTriggered: {
            const now = Date.now()
            const dt = (now - stage.previous) / 1000
            stage.previous = now
            if (dt > .1) stage.slowFrames++
            else stage.slowFrames = 0
            if (stage.slowFrames > 20) stage.unavailable()
            const rotate = stage.hero && stage.online && !drag.pressed && now - stage.touched < 10000
            if (rotate && !settle.running && now - stage.touched > stage.moveTime) stage.spin += Math.min(dt,.06) * 8.6
            if (!drag.pressed) {
                const decay = Math.exp(-9 * dt)
                stage.yaw *= decay
                stage.pitch *= decay
                if (!stage.hero || !stage.online) stage.spin *= decay
            }
            if (stage.ripple) stage.phase = (now % 2200) / 2200
            else if (!rotate && !drag.pressed && Math.abs(stage.yaw) + Math.abs(stage.pitch) +
                     (stage.hero && stage.online ? 0 : Math.abs(stage.spin)) < .02) stop()
        }
    }
    Canvas {
        id: glow
        anchors.fill: parent
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        Connections { target: stage; function onAccentChanged() { glow.requestPaint() } }
        onPaint: {
            const ctx = getContext("2d")
            const x = width/2, y = height/2
            const gradient = ctx.createRadialGradient(x,y,0,x,y,Math.max(1,Math.min(x,y)))
            gradient.addColorStop(0, Qt.alpha(stage.accent, .13))
            gradient.addColorStop(1, "transparent")
            ctx.clearRect(0,0,width,height)
            ctx.fillStyle = gradient
            ctx.fillRect(0,0,width,height)
        }
    }
    View3D {
        id: view
        anchors.fill: parent
        opacity: 1
        environment: SceneEnvironment {
            backgroundMode: SceneEnvironment.Transparent
            antialiasingMode: SceneEnvironment.MSAA
            antialiasingQuality: SceneEnvironment.High
            tonemapMode: SceneEnvironment.TonemapModeAces
        }
        camera: lens
        Node {
            eulerRotation: Qt.vector3d(-stage.el, stage.az, 0)
            PerspectiveCamera {
                id: lens
                // 模型外接球半径小于 136 mm。按短边留白，切换页面只转动视角。
                readonly property real halfField: Math.atan(Math.tan(fieldOfView * Math.PI / 360)
                        * Math.min(1, view.width / Math.max(1, view.height)))
                z: 148 / Math.max(.001, Math.sin(halfField)) / stage.zoom
                fieldOfView: 32
                clipNear: 1
                clipFar: Math.max(3000, z + 200)
            }
        }
        DirectionalLight {
            eulerRotation: Qt.vector3d(-48, 39, 0)
            brightness: (stage.lightFinish ? .64 : 1.46) * (1 - .32 * Math.max(0, -stage.el / 54))
            ambientColor: stage.lightFinish ? "#424247" : stage.blueFinish ? "#a2a5ad" : "#d9d9de"
        }
        // Keep the fill just off the camera axis as it travels between the two earcups.
        DirectionalLight {
            eulerRotation: Qt.vector3d(30 + .115 * stage.az + Math.min(0, stage.el) * .23,
                                         stage.az + .2 * Math.max(0, stage.az), 0)
            brightness: stage.lightFinish ? .18 : stage.blueFinish ? .74 : 1.02
        }
        DirectionalLight {
            eulerRotation: Qt.vector3d(-27, -145, 0)
            brightness: stage.lightFinish ? .62 : 1.65
        }
        DirectionalLight {
            eulerRotation: Qt.vector3d(63, 28, 0)
            brightness: (stage.lightFinish ? .36 : 1.12) * (.24 + Math.max(0, -stage.el / 54) * .9)
        }
        Node {
            id: pivot
            eulerRotation: Qt.vector3d(stage.pitch, stage.yaw + stage.spin + stage.returnYaw, 0)
            RuntimeLoader {
                source: stage.asset
                eulerRotation.y: 0
                y: -6
                scale: Qt.vector3d(1000,1000,1000)
                onStatusChanged: if (status === RuntimeLoader.Success) stage.loaded = true; else if (status === RuntimeLoader.Error) {
                    console.warn(errorString)
                    stage.unavailable()
                }
            }

        }
    }
    Repeater {
        model: stage.ripple ? 2 : 0
        Item {
            required property int index
            readonly property real side: index ? 1 : -1
            readonly property vector3d anchor: Qt.vector3d(side*94,-52,5)
            readonly property vector3d point: {
                const rotation = pivot.sceneTransform
                const camera = lens.sceneTransform
                const size = view.width + view.height
                return view.mapFrom3DScene(pivot.mapPositionToScene(anchor))
            }
            x: point.x
            y: point.y
            Repeater {
                model: 3
                Rectangle {
                    required property int index
                    readonly property real t: (stage.phase + index/3) % 1
                    anchors.centerIn: parent
                    width: 10 + 58*t
                    height: width
                    radius: width/2
                    color: "transparent"
                    border.color: stage.accent
                    border.width: 1.5
                    opacity: .56*(1-t)
                }
            }
        }
    }
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0; color: stage.color }
            GradientStop { position: .10; color: Qt.alpha(stage.color, 0) }
            GradientStop { position: .90; color: Qt.alpha(stage.color, 0) }
            GradientStop { position: 1; color: stage.color }
        }
    }
    MouseArea {
        id: drag
        enabled: true
        anchors.fill: parent
        property real px
        property real py
        onPressed: mouse => { px = mouse.x; py = mouse.y; stage.wake() }
        onPositionChanged: mouse => {
            if (!pressed) return
            stage.yaw += (mouse.x-px)*180/width
            stage.pitch = Math.max(-29,Math.min(29,stage.pitch+(mouse.y-py)*100/height))
            px = mouse.x
            py = mouse.y
        }
        onReleased: stage.wake()
    }
}
