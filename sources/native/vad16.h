// Embedded 16 kHz Silero inference for the LX06. Match the 512/64 frame
// alignment, 96 ms onset and 200 ms tail of the reference sherpa-onnx setup.
// Only the decision is needed. Never accumulate the audio of a speech segment.
#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <fstream>
#include <stdexcept>
#include <memory>
#include "silero_vad.h"

class RoomVad final {
  struct Parameters {
    float w0[128 * 129 * 3], b0[128], w1[64 * 128 * 3], b1[64];
    float w2[64 * 64 * 3], b2[64], w3[128 * 64 * 3], b3[128];
    float iw[512 * 128], hw[512 * 128], ib[512], hb[512];
    float output[128], bias[1];
  };
  static_assert(sizeof(Parameters) == 974340);
  std::unique_ptr<Parameters> weights;
  SileroVadModel net{};
  static constexpr int step = 512, width = step + 64;
  std::array<float, width + 320> audio{};
  int used = 0, voiced = 0, decay = 0, segment = 0;
  bool active = false;

  void update(float p) {
    const bool wasActive = active;
    const bool prolonged = segment > 16 * 16000;
    const float start = prolonged ? .90f : .35f;
    const float keep = start - .15f;
    // Start after four positive windows. Hold during short natural gaps.
    if (!active) {
      voiced = p > start ? voiced + 1 : 0;
      if (voiced >= 4) active = true;
    } else if (p > start) {
      decay = 0;
    } else if (p <= keep) {
      if (!decay)
        decay = 1;
      else if (decay * step >= (prolonged ? 1600 : 3200)) {
        active = false;
        decay = voiced = 0;
      } else
        ++decay;
    } else if (decay)
      ++decay;
    // Count the reference detector's lookback, including the 64-sample
    // overlap, without buffering another copy of the conversation.
    segment = std::min(segment + step, 17 * 16000);
    if (!active) {
      const int tail = wasActive ? (prolonged ? 1600 : 3200) : 2 * width + 1536;
      segment = std::min(segment, tail);
    }
  }

 public:
  explicit RoomVad(const char* path) : weights(std::make_unique<Parameters>()) {
    auto& v = *weights;
    std::ifstream in(path, std::ios::binary);
    if (!in.read(reinterpret_cast<char*>(&v), sizeof(v)) || in.peek() != EOF)
      throw std::runtime_error("model parameters");
    SileroVadWeights data{v.w0, v.b0, v.w1, v.b1, v.w2, v.b2,     v.w3,
                          v.b3, v.iw, v.hw, v.ib, v.hb, v.output, v.bias};
    if (silero_vad_model_init(&net, &data, width) != SILERO_VAD_STATUS_OK)
      throw std::runtime_error("vad init");
  }
  ~RoomVad() { silero_vad_model_free(&net); }
  RoomVad(const RoomVad&) = delete;
  RoomVad& operator=(const RoomVad&) = delete;

  bool accept(const std::array<float, 320>& in) {
    std::copy(in.begin(), in.end(), audio.begin() + used);
    used += in.size();
    if (used >= width) {
      float p;
      if (silero_vad_model_forward(&net, audio.data(), &p) != SILERO_VAD_STATUS_OK ||
          !std::isfinite(p) || p < 0 || p > 1)
        throw std::runtime_error("vad");
      used -= step;
      std::memmove(audio.data(), audio.data() + step, used * sizeof(float));
      update(p);
    }
    return active;
  }
};
