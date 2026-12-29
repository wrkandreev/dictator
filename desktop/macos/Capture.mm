// Loaded by the signed GUI so macOS attributes both permissions to Dictator.
#import <AVFoundation/AVFoundation.h>
#import <CoreAudio/CoreAudio.h>
#import <CoreAudio/AudioHardwareTapping.h>
#import <CoreAudio/CATapDescription.h>
#import <CoreAudio/HostTime.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <memory>
#include <string>
#include <vector>

static AudioObjectPropertyAddress property(AudioObjectPropertySelector key,
        AudioObjectPropertyScope scope = kAudioObjectPropertyScopeGlobal) {
    return {key, scope, kAudioObjectPropertyElementMain};
}

template <class T>
static bool get(AudioObjectID device, AudioObjectPropertyAddress address, T &value) {
    UInt32 size = sizeof(value);
    return AudioObjectGetPropertyData(device, &address, 0, nullptr, &size, &value) == noErr;
}

static NSString *textProperty(AudioObjectID device, AudioObjectPropertySelector key) {
    CFStringRef value = nullptr;
    if (!get(device, property(key), value)) return nil;
    return CFBridgingRelease(value);
}

static NSArray *microphones() {
    AudioObjectID system = kAudioObjectSystemObject;
    auto devices = property(kAudioHardwarePropertyDevices);
    UInt32 size = 0;
    NSMutableArray *result = [NSMutableArray array];
    if (AudioObjectGetPropertyDataSize(system, &devices, 0, nullptr, &size)) return result;
    std::vector<AudioDeviceID> ids(size / sizeof(AudioDeviceID));
    if (AudioObjectGetPropertyData(system, &devices, 0, nullptr, &size, ids.data())) return result;
    auto input = property(kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput);
    for (auto device : ids) {
        if (AudioObjectGetPropertyDataSize(device, &input, 0, nullptr, &size) || !size) continue;
        NSString *uid = textProperty(device, kAudioDevicePropertyDeviceUID);
        NSString *name = textProperty(device, kAudioObjectPropertyName);
        if (uid && name) [result addObject:@[uid, name, @(device)]];
    }
    return result;
}

extern "C" const char *dictator_devices() {
    @autoreleasepool {
        AudioDeviceID mic = 0;
        get(kAudioObjectSystemObject, property(kAudioHardwarePropertyDefaultInputDevice), mic);
        NSString *selected = @"off";
        NSMutableArray *inputs = [NSMutableArray array];
        for (NSArray *row in microphones()) {
            [inputs addObject:@[row[0], row[1]]];
            if (mic == [row[2] unsignedIntValue]) selected = row[0];
        }
        [inputs addObject:@[@"off", @"Без микрофона"]];
        NSMutableArray *outputs = [NSMutableArray array];
        NSString *output = @"off";
        if (@available(macOS 14.2, *)) {
            output = @"system";
            [outputs addObject:@[output, @"Весь звук Mac"]];
        }
        [outputs addObject:@[@"off", @"Без системного звука"]];
        NSDictionary *data = @{@"microphones": inputs, @"default_microphone": selected,
                               @"outputs": outputs, @"default_output": output};
        NSData *json = [NSJSONSerialization dataWithJSONObject:data options:0 error:nil];
        static thread_local std::string answer;
        answer.assign((const char *)json.bytes, json.length);
        return answer.c_str();
    }
}

extern "C" int dictator_mic_permission(bool request) {
    @autoreleasepool {
        auto status = [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio];
        if (status == AVAuthorizationStatusAuthorized) return 1;
        if (status != AVAuthorizationStatusNotDetermined) return -1;
        if (request) {
            [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL) {}];
        }
        return 0;
    }
}

extern "C" uint64_t dictator_clock() {
    return AudioConvertHostTimeToNanos(AudioGetCurrentHostTime());
}

// The HAL callback must never wait for Python, disk I/O or a lock.
constexpr unsigned capacity = 256;
constexpr unsigned maxFrames = 8192;
struct Packet {
    uint64_t start;
    uint32_t frames;
    uint32_t peak;
    int16_t pcm[maxFrames];
};

struct Source {
    AudioDeviceID device = 0;
    AudioDeviceIOProcID proc = nullptr;
    AudioObjectID tap = 0;
    uint32_t rate = 0;
    std::unique_ptr<Packet[]> packets{new Packet[capacity]};
    std::atomic_uint head{0}, tail{0};
    std::atomic_int failure{0};

    ~Source() {
        if (proc) {
            AudioDeviceStop(device, proc);
            AudioDeviceDestroyIOProcID(device, proc);
        }
        if (@available(macOS 14.2, *)) {
            if (tap) {
                if (device) AudioHardwareDestroyAggregateDevice(device);
                AudioHardwareDestroyProcessTap(tap);
            }
        }
    }

    OSStatus systemAudio() API_AVAILABLE(macos(14.2)) {
        CATapDescription *desc = [[CATapDescription alloc] initMonoGlobalTapButExcludeProcesses:@[]];
        desc.name = @"Dictator";
        desc.privateTap = YES;
        desc.muteBehavior = CATapUnmuted;
        OSStatus status = AudioHardwareCreateProcessTap(desc, &tap);
        if (status) return status;
        NSDictionary *config = @{
            @kAudioAggregateDeviceNameKey: @"Dictator",
            @kAudioAggregateDeviceUIDKey: [NSUUID UUID].UUIDString,
            @kAudioAggregateDeviceIsPrivateKey: @YES,
            // Waiting for another app to play would stall REC during a quiet call.
            @kAudioAggregateDeviceTapAutoStartKey: @NO,
            @kAudioAggregateDeviceTapListKey: @[@{
                @kAudioSubTapUIDKey: desc.UUID.UUIDString,
                @kAudioSubTapDriftCompensationKey: @YES
            }]
        };
        return AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)config, &device);
    }

    void push(const AudioTimeStamp *time, const AudioBufferList *input) noexcept {
        if (!input || !input->mNumberBuffers) return;
        const AudioBuffer &buffer = input->mBuffers[0];
        if (!buffer.mData || !buffer.mNumberChannels) return;
        unsigned n = buffer.mDataByteSize / (sizeof(float) * buffer.mNumberChannels);
        if (!n) return;
        const unsigned write = head.load(std::memory_order_relaxed);
        if (n > maxFrames || write - tail.load(std::memory_order_acquire) >= capacity) {
            failure.store(-1);
            return;
        }
        auto &packet = packets[write % capacity];
        packet.start = time && (time->mFlags & kAudioTimeStampHostTimeValid)
            ? AudioConvertHostTimeToNanos(time->mHostTime)
            : dictator_clock() - uint64_t(n) * 1000000000 / rate;
        packet.frames = n;
        packet.peak = 0;
        const float *samples = static_cast<const float *>(buffer.mData);
        for (unsigned i = 0; i < n; ++i) {
            float sum = 0;
            for (unsigned ch = 0; ch < buffer.mNumberChannels; ++ch) sum += *samples++;
            float mono = std::clamp(sum / buffer.mNumberChannels, -1.0f, 1.0f);
            packet.pcm[i] = static_cast<int16_t>(std::lrint(mono * 32767));
            packet.peak = std::max(packet.peak, unsigned(std::abs(int(packet.pcm[i]))));
        }
        head.store(write + 1, std::memory_order_release);
    }

    OSStatus start() {
        AudioStreamBasicDescription format{};
        auto key = property(kAudioDevicePropertyStreamFormat, kAudioObjectPropertyScopeInput);
        if (!get(device, key, format) || format.mFormatID != kAudioFormatLinearPCM ||
            !(format.mFormatFlags & kAudioFormatFlagIsFloat) || format.mBitsPerChannel != 32 ||
            format.mSampleRate < 8000 || format.mSampleRate > 384000) return kAudioHardwareUnsupportedOperationError;
        rate = uint32_t(std::lround(format.mSampleRate));
        OSStatus status = AudioDeviceCreateIOProcID(device, receive, this, &proc);
        if (status) return status;
        return AudioDeviceStart(device, proc);
    }

    static OSStatus receive(AudioDeviceID, const AudioTimeStamp *, const AudioBufferList *input,
            const AudioTimeStamp *time, AudioBufferList *, const AudioTimeStamp *, void *context) {
        static_cast<Source *>(context)->push(time, input);
        return noErr;
    }
};

extern "C" Source *dictator_start(const char *micUID, int *rate, int *error) {
    @autoreleasepool {
        auto capture = std::make_unique<Source>();
        if (micUID) {
            NSString *uid = [NSString stringWithUTF8String:micUID];
            for (NSArray *row in microphones()) {
                if ([row[0] isEqualToString:uid]) capture->device = [row[2] unsignedIntValue];
            }
            if (!capture->device) {
                *error = kAudioHardwareBadDeviceError;
                return nullptr;
            }
        } else if (@available(macOS 14.2, *)) {
            *error = capture->systemAudio();
            if (*error) return nullptr;
        } else {
            *error = kAudioHardwareUnsupportedOperationError;
            return nullptr;
        }
        *error = capture->start();
        if (*error) return nullptr;
        *rate = (int)capture->rate;
        return capture.release();
    }
}

extern "C" int dictator_read(Source *source, Packet *packet) {
    unsigned read = source->tail.load(std::memory_order_relaxed);
    if (read == source->head.load(std::memory_order_acquire)) return source->failure.load();
    const auto &next = source->packets[read % capacity];
    memcpy(packet, &next, offsetof(Packet, pcm) + next.frames * sizeof(int16_t));
    source->tail.store(read + 1, std::memory_order_release);
    return 1;
}

extern "C" void dictator_stop(Source *source) {
    @autoreleasepool { delete source; }
}
