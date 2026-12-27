import AppKit

// Vector artwork rendered at each icon size. A solid warm layer and a
// cooler one share the same isometric drive silhouette.
let directory = URL(fileURLWithPath: CommandLine.arguments[1])
func color(_ hex: UInt32) -> NSColor {
    NSColor(
        srgbRed: CGFloat(hex >> 16) / 255, green: CGFloat((hex >> 8) & 255) / 255,
        blue: CGFloat(hex & 255) / 255, alpha: 1)
}
func drawIcon(_ dim: Int) -> Data {
    let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: dim, pixelsHigh: dim,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    let context = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.current = context
    let g = context.cgContext
    g.scaleBy(x: CGFloat(dim) / 1024, y: CGFloat(dim) / 1024)
    let tile = NSBezierPath(
        roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 185, yRadius: 185)
    g.saveGState()
    g.setShadow(
        offset: CGSize(width: 0, height: -15), blur: 26, color: NSColor.black.withAlphaComponent(0.36).cgColor
    )
    color(0x102339).setFill()
    tile.fill()
    g.restoreGState()
    NSGradient(starting: color(0x304c72), ending: color(0x09152a))!.draw(in: tile, angle: -67)
    NSColor.white.withAlphaComponent(0.20).setStroke()
    tile.lineWidth = 5
    tile.stroke()
    func surface(_ z: CGFloat, _ top: UInt32, _ bottom: UInt32, _ edge: UInt32) {
        func point(_ x: CGFloat, _ y: CGFloat) -> NSPoint { NSPoint(x: x, y: y + z) }
        let rim = NSBezierPath()
        rim.move(to: point(210, 5))
        rim.line(to: point(210, -62))
        rim.curve(to: point(249, -111), controlPoint1: point(210, -86), controlPoint2: point(220, -96))
        rim.line(to: point(462, -217))
        rim.curve(to: point(562, -217), controlPoint1: point(495, -234), controlPoint2: point(529, -234))
        rim.line(to: point(775, -111))
        rim.curve(to: point(814, -62), controlPoint1: point(804, -96), controlPoint2: point(814, -86))
        rim.line(to: point(814, 5))
        rim.close()
        g.saveGState()
        g.setShadow(
            offset: CGSize(width: 0, height: -21), blur: 27,
            color: NSColor.black.withAlphaComponent(0.42).cgColor)
        color(edge).setFill()
        rim.fill()
        g.restoreGState()
        NSGradient(colors: [color(edge), color(bottom), color(edge)])!.draw(in: rim, angle: 0)
        let cap = NSBezierPath()
        cap.move(to: point(245, -42))
        cap.line(to: point(465, -149))
        cap.curve(to: point(559, -149), controlPoint1: point(498, -164), controlPoint2: point(526, -164))
        cap.line(to: point(779, -42))
        cap.curve(to: point(779, 44), controlPoint1: point(826, -19), controlPoint2: point(826, 21))
        cap.line(to: point(559, 151))
        cap.curve(to: point(465, 151), controlPoint1: point(526, 166), controlPoint2: point(498, 166))
        cap.line(to: point(245, 44))
        cap.curve(to: point(245, -42), controlPoint1: point(198, 21), controlPoint2: point(198, -19))
        cap.close()
        NSGradient(starting: color(top), ending: color(bottom))!.draw(in: cap, angle: -66)
        NSColor.white.withAlphaComponent(0.58).setStroke()
        cap.lineWidth = 5
        cap.stroke()
        if dim >= 32 {
            let led = NSBezierPath()
            led.move(to: point(686, -123))
            led.line(to: point(745, -94))
            led.lineCapStyle = .round
            led.lineWidth = 15
            NSColor.white.setStroke()
            led.stroke()
        }
    }
    surface(442, 0x8affff, 0x1c8cff, 0x133ecc)
    surface(630, 0xffec9d, 0xff8e37, 0xec4818)
    let bolt = NSBezierPath()
    for (i, p) in [(602, 727), (412, 632), (498, 632), (428, 537), (625, 647), (535, 647)].enumerated() {
        let pt = NSPoint(x: p.0, y: p.1)
        if i == 0 { bolt.move(to: pt) } else { bolt.line(to: pt) }
    }
    bolt.close()
    NSColor.white.setFill()
    bolt.fill()
    NSGraphicsContext.restoreGraphicsState()
    return bitmap.representation(using: .png, properties: [:])!
}
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let suffix = scale == 1 ? "" : "@2x"
        let path = directory.appendingPathComponent("icon_\(size)x\(size)\(suffix).png")
        try drawIcon(size * scale).write(to: path)
    }
}

// Optional second destination packages the identical vector artwork for
// Windows. No raster resampling. The largest ICO size has byte value 0.
if CommandLine.arguments.count == 3 {
    let assets = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
    try FileManager.default.createDirectory(at: assets, withIntermediateDirectories: true)
    let sizes = [16, 20, 24, 28, 32, 36, 40, 44, 48, 56, 60, 64, 72, 80, 96, 128, 256]
    var ico = Data()
    var pixels = Data()
    func appendLE<T: FixedWidthInteger>(_ value: T) {
        withUnsafeBytes(of: value.littleEndian) { ico.append(contentsOf: $0) }
    }
    appendLE(UInt16(0))
    appendLE(UInt16(1))
    appendLE(UInt16(sizes.count))
    for size in sizes {
        let png = drawIcon(size)
        let dim = UInt8(truncatingIfNeeded: size)
        ico.append(contentsOf: [dim, dim, 0, 0])
        appendLE(UInt16(1))
        appendLE(UInt16(32))
        appendLE(UInt32(png.count))
        appendLE(UInt32(6 + sizes.count * 16 + pixels.count))
        pixels.append(png)
        if [16, 24, 32, 48, 64, 128, 256].contains(size) {
            try png.write(to: assets.appendingPathComponent("vsFS-\(size).png"), options: .atomic)
        }
    }
    ico.append(pixels)
    try ico.write(to: assets.appendingPathComponent("vsFS.ico"), options: .atomic)
    try drawIcon(1024).write(to: assets.appendingPathComponent("vsFS-1024.png"), options: .atomic)
}
