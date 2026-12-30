// Offline macOS Vision worker. PNG on stdin. Only the local redactor reads stdout.
// Never persist recognized words or use network-based language models.
import Foundation
import Vision
import ImageIO

struct Word: Encodable {
    let text: String
    let confidence: Float
    let box: [Int]
}

func words(in data: Data) throws -> [Word] {
    guard let source = CGImageSourceCreateWithData(data as CFData, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        throw CocoaError(.fileReadCorruptFile)
    }
    let read = VNRecognizeTextRequest()
    read.recognitionLevel = .accurate
    read.recognitionLanguages = ["ko-KR", "en-US"]
    read.usesLanguageCorrection = false
    read.minimumTextHeight = 0.002
    let barcodes = VNDetectBarcodesRequest()
    try VNImageRequestHandler(cgImage: image).perform([read, barcodes])
    guard let observations = read.results, let codes = barcodes.results else {
        throw CocoaError(.fileReadUnknown)
    }
    // Hatching can look like a barcode. Hold only for one read with certainty.
    if codes.contains(where: { $0.confidence >= 0.8 }) { exit(3) }
    return observations.compactMap { observation in
        guard let word = observation.topCandidates(1).first else { return nil }
        let rect = VNImageRectForNormalizedRect(observation.boundingBox, image.width, image.height)
        return Word(text: word.string, confidence: word.confidence, box: [
            max(0, Int(floor(rect.minX))), max(0, image.height - Int(ceil(rect.maxY))),
            min(image.width, Int(ceil(rect.maxX))), min(image.height, image.height - Int(floor(rect.minY)))
        ])
    }
}

do {
    let result = try words(in: FileHandle.standardInput.readDataToEndOfFile())
    FileHandle.standardOutput.write(try JSONEncoder().encode(result))
} catch {
    // A decode error or OCR failure must never be treated as a clean page.
    exit(2)
}
