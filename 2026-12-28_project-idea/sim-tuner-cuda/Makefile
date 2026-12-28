NVCC ?= /usr/local/cuda/bin/nvcc
CUDA_ARCH ?= sm_89
CXXFLAGS := -O2 -std=c++17
NVCC_FLAGS := $(CXXFLAGS) -arch=$(CUDA_ARCH) -Xcompiler -Wall,-Wextra

TARGET := build/sim_tuner_cuda
SRCS := src/main.cu src/queuing_kernel.cu
HDRS := src/simulation_types.hpp

.PHONY: all clean run

all: $(TARGET)

$(TARGET): $(SRCS) $(HDRS)
	@mkdir -p build
	$(NVCC) $(NVCC_FLAGS) $(SRCS) -o $(TARGET)

run: $(TARGET)
	./$(TARGET) --scenarios 1024 --jobs 1024 --format csv --output build/results.csv

clean:
	rm -rf build
