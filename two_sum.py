def two_sum(nums, target):
    """
    两数之和：在数组中找到两个数，使它们的和等于 target。
    返回下标索引（从 0 开始），保证每个元素只使用一次。
    """
    num_to_index = {}
    for i, num in enumerate(nums):
        complement = target - num
        if complement in num_to_index:
            return [num_to_index[complement], i]
        num_to_index[num] = i
    return None  # 不存在满足条件的两个数


if __name__ == "__main__":
    nums = [2, 7, 11, 15]
    target = 9
    result = two_sum(nums, target)
    print(f"数组: {nums}, 目标和: {target}, 结果下标: {result}")
