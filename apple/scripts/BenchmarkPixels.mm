// Optional macOS benchmark library. The application never loads this code.
#import <Accelerate/Accelerate.h>
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <string>
#include <vector>

// One operation per dispatch, including both copies and completion. The reference
// implementations run independently in Python on the same packed RGB bytes.
static const char *source = R"metal(
#include <metal_stdlib>
using namespace metal;
kernel void pixels(device const uchar *src [[buffer(0)]], device uchar *dst [[buffer(1)]],
                   device const uchar *table [[buffer(2)]], constant uint2 &args [[buffer(3)]],
                   uint i [[thread_position_in_grid]]) {
    uint r = src[3*i], g = src[3*i+1], b = src[3*i+2];
    if (args.x == 0) {
        dst[3*i] = b;
        dst[3*i+1] = g;
        dst[3*i+2] = r;
    } else if (args.x == 1) {
        dst[i] = (9798*r + 19235*g + 3735*b + 16384) >> 15;
    } else if (args.x == 2) {
        dst[i] = max(table[3*r], max(table[3*g+1], table[3*b+2]));
    } else {
        device float *out = reinterpret_cast<device float *>(dst);
        device const float *lut = reinterpret_cast<device const float *>(table);
        int hi = max(r, max(g, b)), spread = hi - int(min(r, min(g, b))), blue = int(b) - int(r);
        // Same float32 tables as the normalizations in condition._colour_fields.
        float light = lut[hi], cool = lut[256+255+blue], uncoloured = lut[767+spread];
        if (args.x == 4) {
            out[i] = (lut[1027] * light) * cool * uncoloured;
            out[args.y+i] = hi >= lut[1023] ? lut[1027] : 0.0f;
            return;
        }
        bool fill = hi < lut[1023], neutral = spread < lut[1024] && hi >= lut[1025];
        bool backing = neutral && blue > lut[1026];
        out[i] = fill ? 255.0f : lut[1027] * min(uncoloured, light*cool);
        out[args.y+i] = neutral && !backing ? lut[1027] : 0.0f;
        out[2*args.y+i] = backing || fill ? 255.0f : 0.0f;
    }
}
)metal";

static id<MTLDevice> device;
static id<MTLCommandQueue> queue;
static id<MTLComputePipelineState> pipeline;

extern "C" const char *prepareMetal() {
    @autoreleasepool {
        device = MTLCreateSystemDefaultDevice();
        if (!device) return nullptr;
        NSError *error = nil;
        MTLCompileOptions *options = [MTLCompileOptions new];
        options.mathMode = MTLMathModeSafe;
        auto library = [device newLibraryWithSource:@(source) options:options error:&error];
        if (library) {
            auto kernel = [library newFunctionWithName:@"pixels"];
            pipeline = [device newComputePipelineStateWithFunction:kernel error:&error];
        }
        if (!pipeline) {
            NSLog(@"Metal compilation failed: %@", error);
            return nullptr;
        }
        queue = [device newCommandQueue];
        static const std::string name(device.name.UTF8String);
        return queue ? name.c_str() : nullptr;
    }
}

extern "C" int metalPixels(unsigned op, unsigned count, const void *rgb, const void *table, void *out) {
    @autoreleasepool {
        if (!queue || op > 4 || !count || count > UINT32_MAX/12) return -1;
        const size_t size = count * (op == 0 ? 3 : op == 3 ? 12 : op == 4 ? 8 : 1);
        const auto storage = MTLResourceStorageModeShared;
        auto input = [device newBufferWithBytes:rgb length:3*count options:storage];
        auto output = [device newBufferWithLength:size options:storage];
        auto lookup = [device newBufferWithBytes:table length:op >= 3 ? 1028*sizeof(float) : 768 options:storage];
        if (!input || !output || !lookup) return -2;
        auto command = [queue commandBuffer];
        auto encoder = [command computeCommandEncoder];
        if (!encoder) return -3;
        unsigned args[] = {op, count};
        [encoder setComputePipelineState:pipeline];
        [encoder setBuffer:input offset:0 atIndex:0];
        [encoder setBuffer:output offset:0 atIndex:1];
        [encoder setBuffer:lookup offset:0 atIndex:2];
        [encoder setBytes:args length:sizeof(args) atIndex:3];
        [encoder dispatchThreads:MTLSizeMake(count, 1, 1)
            threadsPerThreadgroup:MTLSizeMake(MIN(256, pipeline.maxTotalThreadsPerThreadgroup), 1, 1)];
        [encoder endEncoding];
        [command commit];
        [command waitUntilCompleted];
        if (command.status != MTLCommandBufferStatusCompleted) return -4;
        memcpy(out, output.contents, size);
        return 0;
    }
}

extern "C" int acceleratePixels(unsigned op, size_t width, size_t height, void *rgb, void *out) {
    const size_t count = width*height;
    if (op > 1 || !count || count > UINT32_MAX/12) return -1;
    vImage_Buffer input = {rgb, height, width, 3*width};
    vImage_Buffer output = {out, height, width, op == 0 ? 3*width : width};
    std::vector<uint8_t> bytes(count*(op == 0 ? 3 : 4));
    const auto flags = kvImageNoFlags;
    if (op == 0) {
        vImage_Buffer red = {bytes.data(), height, width, width};
        vImage_Buffer green = {bytes.data()+count, height, width, width};
        vImage_Buffer blue = {bytes.data()+2*count, height, width, width};
        auto status = vImageConvert_RGB888toPlanar8(&input, &red, &green, &blue, flags);
        return status ? status : vImageConvert_Planar8toRGB888(&blue, &green, &red, &output, flags);
    }
    vImage_Buffer argb = {bytes.data(), height, width, 4*width};
    auto status = vImageConvert_RGB888toARGB8888(&input, nullptr, 255, &argb, false, flags);
    const int16_t weights[] = {0, 9798, 19235, 3735};
    return status ? status : vImageMatrixMultiply_ARGB8888ToPlanar8(
        &argb, &output, weights, 32768, nullptr, 16384, flags);
}
