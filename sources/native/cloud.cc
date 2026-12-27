// ARM64 cloud build. Only local echo cancellation, endpoint features and
// conversion of one accepted turn. No recognizer weights, tokens, microphone
// device, storage, network or cloud credentials.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

int frontMain(const char*, const char*);
void prepare(std::vector<float>&);

int main(int n, char** args) {
  try {
    if (n == 4 && !std::strcmp(args[1], "--front")) return frontMain(args[2], args[3]);
    if (n != 2 || std::strcmp(args[1], "--mono")) return 2;
    uint32_t count;
    for (;;) {
      auto size = fread(&count, 1, 4, stdin);
      if (size == 0 && feof(stdin)) return 0;
      if (size != 4 || count < 1600 || count > 480000) return 1;
      std::vector<float> samples(count);
      if (fread(samples.data(), sizeof(float), count, stdin) != count) return 1;
      prepare(samples);
      std::vector<int16_t> output(count);
      for (uint32_t i = 0; i < count; i++) output[i] = int16_t(samples[i] * 32768.f);
      if (fwrite(output.data(), 2, count, stdout) != count || fflush(stdout)) return 3;
    }
  } catch (...) {
    return 1;
  }
}
