# IVE-owned native tools, built next to the pinned ipb helper.
#
# Run from the prepared runtime directory (the copy of ../ipb), with this
# folder copied to ./ive-native:
#
#   make -f ive-native/Makefile IVE_TAG=<tag> build/ive-frame-<tag>
#   make -f ive-native/Makefile IVE_TAG=<tag> build/ive-hid-resident-<tag>
#
# The pinned Makefile supplies the flags and the glue objects, so the resident
# helper links exactly what build/ipb-helper links. Nothing here installs,
# downloads or touches a device.
include Makefile

IVE_DIR := ive-native
IVE_TAG ?= dev
IVE_FRAME := $(BUILD_DIR)/ive-frame-$(IVE_TAG)
IVE_RESIDENT := $(BUILD_DIR)/ive-hid-resident-$(IVE_TAG)

# Screenshot downscaling and digests: public frameworks only.
$(IVE_FRAME): $(IVE_DIR)/ive_frame.m | $(BUILD_DIR)
	clang -fobjc-arc -O2 -Wall -Wextra -o $@ $< \
		-framework Foundation -framework ImageIO -framework CoreGraphics

# Resident HID helper: includes the pinned action_sender.m unchanged.
$(BUILD_DIR)/ive-hid-resident-$(IVE_TAG).o: $(IVE_DIR)/ive_hid_resident.m $(SOURCES_DIR)/action_sender.m | $(BUILD_DIR)
	clang -fno-objc-arc -fblocks -I$(SOURCES_DIR) \
		-F/Library/Developer/PrivateFrameworks \
		-F$(SDK_PRIVATE_FRAMEWORKS) \
		-c $< -o $@

$(IVE_RESIDENT): $(BUILD_DIR)/ive-hid-resident-$(IVE_TAG).o $(MIRROR_GLUE)
	swiftc $^ -o $@ $(DEVICE_LDFLAGS)
