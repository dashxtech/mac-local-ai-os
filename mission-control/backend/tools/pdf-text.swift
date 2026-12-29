// Extracts plain text from a PDF with Apple PDFKit (no Python packages needed).
// Usage: swift pdf-text.swift <file.pdf>   (or compile: swiftc -O pdf-text.swift -o pdf-text)
import Foundation
import PDFKit

guard CommandLine.arguments.count == 2,
      let doc = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])) else {
    FileHandle.standardError.write("cannot open PDF\n".data(using: .utf8)!)
    exit(2)
}

var out = ""
for i in 0..<doc.pageCount {
    if let page = doc.page(at: i) {
        out += "\n--- page \(i + 1) ---\n" + (page.string ?? "")
    }
}
FileHandle.standardOutput.write(out.data(using: .utf8)!)
