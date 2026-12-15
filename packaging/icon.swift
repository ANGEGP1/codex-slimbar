// swift packaging/icon.swift /path/to/AppIcon.iconset
// Draw in a 1024-point, bottom-left coordinate system. No fonts or screen required.
import AppKit

let space = CGColorSpace(name: CGColorSpace.sRGB)!
func color(_ hex: Int, _ alpha: CGFloat = 1) -> CGColor {
    let rgb = [16, 8, 0].map { CGFloat((hex >> $0) & 255) / 255 }
    return CGColor(colorSpace: space, components: rgb + [alpha])!
}

func gradient(_ colors: [CGColor]) -> CGGradient {
    CGGradient(colorsSpace: space, colors: colors as CFArray, locations: nil)!
}

func bitmap(_ side: Int) -> CGContext {
    CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: 0,
              space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
}

// Ease each straight edge into the corner instead of joining four circular arcs.
func tile(inset: CGFloat = 0) -> CGPath {
    let p = CGMutablePath()
    p.move(to: CGPoint(x: -160, y: 412))
    for i in 0..<4 {
        let t = CGAffineTransform(rotationAngle: -.pi * CGFloat(i) / 2)
        func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: y).applying(t) }
        p.addLine(to: pt(160, 412))
        p.addCurve(to: pt(310, 391), control1: pt(238, 412), control2: pt(275, 408))
        p.addCurve(to: pt(391, 310), control1: pt(346, 374), control2: pt(374, 346))
        p.addCurve(to: pt(412, 160), control1: pt(408, 275), control2: pt(412, 238))
    }
    p.closeSubpath()
    let k = (412 - inset) / 412
    var t = CGAffineTransform(translationX: 512, y: 512).scaledBy(x: k, y: k)
    return p.copy(using: &t)!
}

func drawTile(_ c: CGContext) {
    c.saveGState()
    c.setShadow(offset: CGSize(width: 0, height: -12), blur: 23, color: color(0x031e1a, 0.36))
    c.addPath(tile())
    c.setFillColor(color(0x00594e))
    c.fillPath()
    c.restoreGState()

    c.saveGState()
    c.addPath(tile())
    c.clip()
    c.drawLinearGradient(gradient([color(0x22d49d), color(0x009174), color(0x004239)]),
                         start: CGPoint(x: 170, y: 915), end: CGPoint(x: 828, y: 100),
                         options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
    func glow(_ x: CGFloat, _ y: CGFloat, _ radius: CGFloat, _ tint: Int, _ alpha: CGFloat) {
        let center = CGPoint(x: x, y: y)
        c.drawRadialGradient(gradient([color(tint, alpha), color(tint, 0)]),
                             startCenter: center, startRadius: 0,
                             endCenter: center, endRadius: radius, options: [])
    }
    glow(266, 936, 510, 0x94ffe1, 0.45)
    glow(144, 150, 540, 0x00d7c0, 0.33)
    glow(889, 840, 400, 0x00b4a1, 0.38)
    glow(643, 243, 430, 0x002c28, 0.33)
    glow(850, 40, 290, 0x13cca2, 0.23)
    // A narrow lit rim, inset so the silhouette remains clean on a dark desktop.
    c.addPath(tile(inset: 3))
    c.setLineWidth(6)
    c.replacePathWithStrokedPath()
    c.clip()
    c.drawLinearGradient(gradient([color(0xffffff, 0.58), color(0xe3fffc, 0.08),
                                   color(0x003331, 0.22)]),
                         start: CGPoint(x: 480, y: 924), end: CGPoint(x: 555, y: 100), options: [])
    c.restoreGState()
}

func drawArrows(_ c: CGContext, compact: Bool) {
    // The two silhouettes are rotations of the same mark. Preserve a clear
    // diagonal gap between the arrowheads even in the smallest Finder icon.
    let strokes = CGMutablePath()
    let tip: CGFloat = compact ? 438 : 454
    for sign: CGFloat in [1, -1] {
        func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
            CGPoint(x: 512 + sign * (x - 512), y: 512 - sign * (y - 512))
        }
        let tail: CGFloat = compact ? 249 : 268
        let wing: CGFloat = compact ? 270 : 283
        strokes.move(to: pt(tail, tail))
        strokes.addLine(to: pt(tip, tip))
        strokes.move(to: pt(wing, tip))
        strokes.addLine(to: pt(tip, tip))
        strokes.addLine(to: pt(tip, wing))
    }
    let arrows = strokes.copy(strokingWithWidth: compact ? 79 : 68,
                              lineCap: .round, lineJoin: .round, miterLimit: 1)
    c.saveGState()
    c.setShadow(offset: CGSize(width: 0, height: -9), blur: 16, color: color(0x002d29, 0.32))
    c.addPath(arrows)
    c.setFillColor(color(0xd3f5eb))
    c.fillPath()
    c.restoreGState()
    c.saveGState()
    c.translateBy(x: 0, y: 3)
    c.addPath(arrows)
    c.clip()
    c.drawLinearGradient(gradient([color(0xffffff), color(0xf7fffd), color(0xedfffb)]),
                         start: CGPoint(x: 320, y: 810), end: CGPoint(x: 710, y: 210),
                         options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
    c.restoreGState()
}

func render(_ side: Int) -> Data {
    let canvas = bitmap(2048)
    canvas.scaleBy(x: 2, y: 2)
    drawTile(canvas)
    drawArrows(canvas, compact: side <= 32)
    let output = bitmap(side)
    output.interpolationQuality = .high
    output.draw(canvas.makeImage()!, in: CGRect(x: 0, y: 0, width: side, height: side))
    let image = NSBitmapImageRep(cgImage: output.makeImage()!)
    return image.representation(using: .png, properties: [:])!
}

guard CommandLine.arguments.count == 2 else {
    fputs("Usage: swift packaging/icon.swift /path/to/AppIcon.iconset\n", stderr)
    exit(64)
}
let directory = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
var images: [Int: Data] = [:]
for points in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let side = points * scale
        if images[side] == nil { images[side] = autoreleasepool { render(side) } }
        let filename = "icon_\(points)x\(points)\(scale == 2 ? "@2x" : "").png"
        try images[side]!.write(to: directory.appendingPathComponent(filename), options: .atomic)
    }
}
