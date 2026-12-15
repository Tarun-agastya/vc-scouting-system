// What is in a picture, read on this Mac with Apple's Vision framework — no
// network. templates/one_pager/sanitize.py uses it so that deck pictures with
// text, figures or people never go to the company GPT (owner, 9 Dec 2026).
//
//   swiftc -O imagecheck.swift -o imagecheck
//   ./imagecheck a.jpg b.png      → one JSON line per picture:
//   {"file": "a.jpg", "words": 3, "digits": 0, "faces": 0, "ok": true}
import Foundation
import Vision
import AppKit

func check(_ path: String) -> [String: Any] {
    var out: [String: Any] = ["file": (path as NSString).lastPathComponent, "ok": false]
    guard let img = NSImage(contentsOfFile: path),
          let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        out["error"] = "unreadable"
        return out
    }
    let text = VNRecognizeTextRequest()
    text.recognitionLevel = .accurate
    text.usesLanguageCorrection = false
    let faces = VNDetectFaceRectanglesRequest()
    let humans = VNDetectHumanRectanglesRequest()
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    do {
        try handler.perform([text, faces, humans])
    } catch {
        out["error"] = "vision failed"
        return out
    }
    var words = 0
    var digits = 0
    for obs in text.results ?? [] {
        guard let s = obs.topCandidates(1).first, s.confidence > 0.3 else { continue }
        words += s.string.split(whereSeparator: { $0 == " " }).count
        digits += s.string.filter { $0.isNumber }.count
    }
    out["words"] = words
    out["digits"] = digits
    out["faces"] = (faces.results ?? []).count
    out["people"] = (humans.results ?? []).filter { $0.confidence > 0.5 }.count
    out["ok"] = true
    return out
}

for path in CommandLine.arguments.dropFirst() {
    let row = check(path)
    if let data = try? JSONSerialization.data(withJSONObject: row),
       let line = String(data: data, encoding: .utf8) {
        print(line)
    }
}
