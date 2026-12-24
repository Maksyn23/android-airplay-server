// swiftc -O make_clip.swift -o make_clip && ./make_clip <dir>  -> 60 s, 1080p60 H.264 + silent AAC, HLS fMP4
import AVFoundation
import UniformTypeIdentifiers
final class Out: NSObject, AVAssetWriterDelegate {
  let dir: String; var n = 0
  var list = "#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:4\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-MAP:URI=\"init.mp4\"\n"
  init(_ d: String) { dir = d }
  func assetWriter(_ w: AVAssetWriter, didOutputSegmentData data: Data, segmentType: AVAssetSegmentType, segmentReport: AVAssetSegmentReport?) {
    if segmentType == .initialization { try! data.write(to: URL(fileURLWithPath: dir + "/init.mp4")); return }
    try! data.write(to: URL(fileURLWithPath: dir + "/s\(n).m4s"))
    list += "#EXTINF:\(segmentReport?.trackReports.first?.duration.seconds ?? 4),\ns\(n).m4s\n"; n += 1
  }
}
let dir = CommandLine.arguments[1], W = 1920, H = 1080
try! FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
let w = AVAssetWriter(contentType: UTType(AVFileType.mp4.rawValue)!)
w.outputFileTypeProfile = .mpeg4AppleHLS; w.preferredOutputSegmentInterval = CMTime(seconds: 4, preferredTimescale: 600); w.initialSegmentStartTime = .zero
let out = Out(dir); w.delegate = out
let v = AVAssetWriterInput(mediaType: .video, outputSettings: [AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: W, AVVideoHeightKey: H,
  AVVideoCompressionPropertiesKey: [AVVideoMaxKeyFrameIntervalKey: 120, AVVideoAverageBitRateKey: 6000000, AVVideoAllowFrameReorderingKey: false]])
let ad = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: v, sourcePixelBufferAttributes: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
  kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H])
let a = AVAssetWriterInput(mediaType: .audio, outputSettings: [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 44100, AVNumberOfChannelsKey: 2, AVEncoderBitRateKey: 128000])
func fail(_ why: String) -> Never { FileHandle.standardError.write((why + "\n").data(using: .utf8)!); exit(1) }
func wait(_ input: AVAssetWriterInput) { let end = Date().addingTimeInterval(10); while !input.isReadyForMoreMediaData { if Date() > end || w.status == .failed { fail("writer stalled: \(String(describing: w.error))") }; usleep(300) } }
w.add(v); w.add(a); guard w.startWriting() else { fail("cannot start: \(String(describing: w.error))") }; w.startSession(atSourceTime: .zero)
var asbd = AudioStreamBasicDescription(mSampleRate: 44100, mFormatID: kAudioFormatLinearPCM, mFormatFlags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
  mBytesPerPacket: 4, mFramesPerPacket: 1, mBytesPerFrame: 4, mChannelsPerFrame: 2, mBitsPerChannel: 16, mReserved: 0)
var fd: CMAudioFormatDescription?
CMAudioFormatDescriptionCreate(allocator: nil, asbd: &asbd, layoutSize: 0, layout: nil, magicCookieSize: 0, magicCookie: nil, extensions: nil, formatDescriptionOut: &fd)
func silence(_ k: Int) -> CMSampleBuffer {
  var b: CMBlockBuffer?, s: CMSampleBuffer?; let n = 735 * 4
  CMBlockBufferCreateWithMemoryBlock(allocator: nil, memoryBlock: nil, blockLength: n, blockAllocator: nil, customBlockSource: nil, offsetToData: 0, dataLength: n, flags: kCMBlockBufferAssureMemoryNowFlag, blockBufferOut: &b)
  CMBlockBufferFillDataBytes(with: 0, blockBuffer: b!, offsetIntoDestination: 0, dataLength: n)
  CMAudioSampleBufferCreateReadyWithPacketDescriptions(allocator: nil, dataBuffer: b!, formatDescription: fd!, sampleCount: 735, presentationTimeStamp: CMTime(value: Int64(k * 735), timescale: 44100), packetDescriptions: nil, sampleBufferOut: &s)
  return s!
}
var noise = [UInt8](repeating: 0, count: 8_000_000); for q in 0..<noise.count { noise[q] = UInt8.random(in: 60...110) }
for f in 0..<3600 {
  wait(a)
  guard a.append(silence(f)) else { fail("audio append failed: \(String(describing: w.error))") }
  wait(v)
  var pb: CVPixelBuffer?; CVPixelBufferPoolCreatePixelBuffer(nil, ad.pixelBufferPool!, &pb); CVPixelBufferLockBaseAddress(pb!, [])
  let p = CVPixelBufferGetBaseAddress(pb!)!, bpr = CVPixelBufferGetBytesPerRow(pb!)
  memset(p, 60, bpr * H); memset(p + bpr * ((f * 4) % 1050), 200, bpr * 20)
  for y in 100..<500 { noise.withUnsafeBytes { _ = memcpy(p + bpr * y + 800, $0.baseAddress! + (y * 2000 + f * 64) % 7_000_000, 1200) } }
  CVPixelBufferUnlockBaseAddress(pb!, []); guard ad.append(pb!, withPresentationTime: CMTime(value: Int64(f), timescale: 60)) else { fail("video append failed: \(String(describing: w.error))") }
}
v.markAsFinished(); a.markAsFinished(); let sem = DispatchSemaphore(value: 0); w.finishWriting { sem.signal() }; sem.wait()
if w.status != .completed || out.n == 0 { fail("writing failed: \(String(describing: w.error))") }
try! (out.list + "#EXT-X-ENDLIST\n").write(toFile: dir + "/v.m3u8", atomically: true, encoding: .utf8); print(out.n, "segments, status", w.status.rawValue)
