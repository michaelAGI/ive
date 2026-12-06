// IVE frame tool. Public frameworks only; never opens a device connection.
//
//   ive-frame <input.png> <output.jpg|-> <max_edge> <quality>
//
// Reads one screenshot and prints one JSON line:
//   width/height          pixel size of the input (device pixels)
//   out_width/out_height  size of the written JPEG ("-" writes no file)
//   pixel_sha256          digest of the decoded pixels, independent of PNG metadata
//   signature             32x64 area-averaged luminance grid, hex, for stability checks
//
// Exit codes: 0 ok, 2 usage, 3 the input could not be decoded, 4 the output
// could not be written.
#import <Foundation/Foundation.h>
#import <ImageIO/ImageIO.h>
#import <CoreGraphics/CoreGraphics.h>
#import <CommonCrypto/CommonDigest.h>

enum { GRID_W = 32, GRID_H = 64, MAX_SIDE = 10000 };

static int fail(int code, const char *message) {
    fprintf(stderr, "ive-frame: %s\n", message);
    return code;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 5) {
            return fail(2, "usage: ive-frame <input.png> <output.jpg|-> <max_edge> <quality>");
        }
        long max_edge = strtol(argv[3], NULL, 10);
        long quality = strtol(argv[4], NULL, 10);
        if (max_edge < 64 || max_edge > MAX_SIDE || quality < 1 || quality > 100) {
            return fail(2, "max_edge must be 64..10000 and quality 1..100");
        }
        NSURL *input = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[1]]];
        CGImageSourceRef source = CGImageSourceCreateWithURL((__bridge CFURLRef)input, NULL);
        CGImageRef image = source ? CGImageSourceCreateImageAtIndex(source, 0, NULL) : NULL;
        if (source) CFRelease(source);
        if (!image) {
            return fail(3, "the input is not a readable image");
        }
        size_t width = CGImageGetWidth(image), height = CGImageGetHeight(image);
        if (width < 1 || height < 1 || width > MAX_SIDE || height > MAX_SIDE) {
            CGImageRelease(image);
            return fail(3, "the input has an unsupported size");
        }

        // Decode once into a fixed RGBX layout so both digests see the same bytes.
        CGColorSpaceRef rgb = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        CGBitmapInfo layout = (CGBitmapInfo)kCGImageAlphaNoneSkipLast | kCGBitmapByteOrder32Big;
        CGContextRef full = CGBitmapContextCreate(NULL, width, height, 8, 0, rgb, layout);
        if (!full) {
            CGColorSpaceRelease(rgb);
            CGImageRelease(image);
            return fail(3, "the input could not be decoded");
        }
        CGContextSetInterpolationQuality(full, kCGInterpolationNone);
        CGContextDrawImage(full, CGRectMake(0, 0, width, height), image);
        const uint8_t *pixels = CGBitmapContextGetData(full);
        size_t stride = CGBitmapContextGetBytesPerRow(full);

        CC_SHA256_CTX hash;
        CC_SHA256_Init(&hash);
        uint64_t *sums = calloc(GRID_W * GRID_H, sizeof(uint64_t));
        uint32_t *counts = calloc(GRID_W * GRID_H, sizeof(uint32_t));
        for (size_t y = 0; y < height; y++) {
            const uint8_t *row = pixels + y * stride;
            CC_SHA256_Update(&hash, row, (CC_LONG)(width * 4));
            size_t cell_row = (y * GRID_H / height) * GRID_W;
            for (size_t x = 0; x < width; x++) {
                const uint8_t *p = row + x * 4;
                size_t cell = cell_row + x * GRID_W / width;
                sums[cell] += (uint32_t)(p[0] * 77 + p[1] * 150 + p[2] * 29) >> 8;
                counts[cell]++;
            }
        }
        unsigned char digest[CC_SHA256_DIGEST_LENGTH];
        CC_SHA256_Final(digest, &hash);

        size_t out_width = 0, out_height = 0;
        int status = 0;
        if (strcmp(argv[2], "-") != 0) {
            size_t longest = width > height ? width : height;
            double scale = longest > (size_t)max_edge ? (double)max_edge / (double)longest : 1.0;
            out_width = (size_t)llround((double)width * scale);
            out_height = (size_t)llround((double)height * scale);
            if (out_width < 1) out_width = 1;
            if (out_height < 1) out_height = 1;
            CGContextRef scaled = CGBitmapContextCreate(NULL, out_width, out_height, 8, 0, rgb, layout);
            CGImageRef result = NULL;
            if (scaled) {
                CGContextSetInterpolationQuality(scaled, kCGInterpolationHigh);
                CGContextDrawImage(scaled, CGRectMake(0, 0, out_width, out_height), image);
                result = CGBitmapContextCreateImage(scaled);
                CGContextRelease(scaled);
            }
            NSURL *output = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[2]]];
            CGImageDestinationRef destination = result
                ? CGImageDestinationCreateWithURL((__bridge CFURLRef)output, CFSTR("public.jpeg"), 1, NULL) : NULL;
            if (destination) {
                NSDictionary *options = @{(__bridge NSString *)kCGImageDestinationLossyCompressionQuality: @((double)quality / 100.0)};
                CGImageDestinationAddImage(destination, result, (__bridge CFDictionaryRef)options);
                if (!CGImageDestinationFinalize(destination)) status = 4;
                CFRelease(destination);
            } else {
                status = 4;
            }
            if (result) CGImageRelease(result);
        }

        if (status == 0) {
            char signature[GRID_W * GRID_H * 2 + 1];
            for (size_t i = 0; i < GRID_W * GRID_H; i++) {
                unsigned value = counts[i] ? (unsigned)(sums[i] / counts[i]) : 0;
                snprintf(signature + i * 2, 3, "%02x", value > 255 ? 255 : value);
            }
            char digest_hex[CC_SHA256_DIGEST_LENGTH * 2 + 1];
            for (size_t i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) {
                snprintf(digest_hex + i * 2, 3, "%02x", digest[i]);
            }
            printf("{\"width\":%zu,\"height\":%zu,\"out_width\":%zu,\"out_height\":%zu,\"pixel_sha256\":\"%s\",\"signature\":\"%s\"}\n",
                   width, height, out_width, out_height, digest_hex, signature);
        }
        free(sums);
        free(counts);
        CGContextRelease(full);
        CGColorSpaceRelease(rgb);
        CGImageRelease(image);
        return status ? fail(status, "the output could not be written") : 0;
    }
}
