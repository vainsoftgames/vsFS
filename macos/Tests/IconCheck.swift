import AppKit

func render(_ image: NSImage, _ dim: Int) -> NSBitmapImageRep {
    let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: dim, pixelsHigh: dim, bitsPerSample: 8, samplesPerPixel: 4,
        hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: dim * 4, bitsPerPixel: 32)!
    let ctx = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = ctx
    image.draw(in: NSRect(x: 0, y: 0, width: dim, height: dim), from: .zero, operation: .copy, fraction: 1)
    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    return bitmap
}
let root = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let expected = NSImage(contentsOfFile: CommandLine.arguments[2])!
let icon = NSWorkspace.shared.icon(forFile: root.path)
let props = try (root as NSURL).resourceValues(forKeys: [
    .effectiveIconKey, .customIconKey, .volumeNameKey, .volumeIsLocalKey,
])
var imgs = ["workspace": icon, "expected": expected]
if let effective = props[.effectiveIconKey] as? NSImage { imgs["effective"] = effective }
if let custom = props[.customIconKey] as? NSImage { imgs["custom"] = custom }
precondition(imgs["effective"] != nil, "macOS did not provide an effective volume icon")
for (name, img) in imgs where name != "expected" {
    let actual = render(img, 128)
    let target = render(expected, 128)
    let count = 128 * 128 * 4
    var error = 0
    for i in 0..<count { error += abs(Int(actual.bitmapData![i]) - Int(target.bitmapData![i])) }
    print(name, img.size, "mean channel error", Double(error) / Double(count))
    precondition(Double(error) / Double(count) < 2, "Finder resolved a different drive icon")
}
